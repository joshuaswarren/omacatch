//! `omacatch-app`: the resident GTK4 + libadwaita window.
//!
//! One instance per user (an advisory lock in `$XDG_RUNTIME_DIR/omacatch`). It listens on a unix
//! socket for the launcher's `show`; closing the window hides it and the process stays, so a
//! wake is a present, not a start. The editor never touches the disk: each buffer change is a
//! splice sent to the store thread, which journals and fsyncs it.

mod hypr;
mod palette;
mod pills;
mod sidebar;
mod styler;
mod theme;

use std::cell::{Cell, RefCell};
use std::fs::File;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::{UnixListener, UnixStream};
use std::rc::Rc;
use std::sync::Arc;
use std::time::{Duration, Instant};

use adw::prelude::*;
use gtk::{gio, glib};
use omacatch_core::config;
use omacatch_core::engine::{Core, Engine};
use omacatch_core::launch::{self, Timeout};
use omacatch_core::model::{Note, Op, now};
use omacatch_core::{net, sync};

const APP_ID: &str = "com.omarchy.Omacatch";

thread_local! {
    static TRACE: Option<Instant> = std::env::var_os("OMACATCH_TRACE").map(|_| Instant::now());
}

/// `OMACATCH_TRACE=1`: print each startup stage's offset from process start.
fn trace(stage: &str) {
    TRACE.with(|t| {
        if let Some(t) = t {
            eprintln!("trace {stage} {:.2} ms", t.elapsed().as_secs_f64() * 1e3);
        }
    });
}

struct Ui {
    window: adw::ApplicationWindow,
    view: gtk::TextView,
    buffer: gtk::TextBuffer,
    chars: gtk::Label,
    engine: Arc<Engine>,
    note: RefCell<Option<String>>,
    /// Set while the buffer is filled programmatically, so that fill is not journaled.
    loading: Cell<bool>,
    timeout: Cell<Timeout>,
    /// Hyprland, when present: hide parks the window instead of unmapping it.
    hypr: Option<hypr::Hypr>,
    address: RefCell<Option<String>>,
    parked: Cell<bool>,
    sidebar: sidebar::Sidebar,
    pills: pills::Pills,
    palette: palette::Palette,
    /// Lines an edit touched, restyled once the buffer has changed.
    dirty: Cell<Option<(i32, i32)>>,
    sync_state: gtk::Label,
    _syncer: Option<net::Syncer>,
    _theme: (gtk::CssProvider, Vec<gio::FileMonitor>),
}

/// Run `f` on the store thread; the answer arrives on the returned channel.
fn ask<R: Send + 'static>(engine: &Engine, f: impl FnOnce(&mut Core) -> R + Send + 'static) -> async_channel::Receiver<R> {
    let (tx, rx) = async_channel::bounded(1);
    engine.exec(move |c| {
        let _ = tx.send_blocking(f(c));
    });
    rx
}

fn main() -> glib::ExitCode {
    let started = Instant::now();
    trace("main");
    let t0: Option<u128> = std::env::var("OMACATCH_T0").ok().and_then(|v| v.parse().ok());
    let rt = config::runtime_dir();
    let _ = std::fs::create_dir_all(&rt);

    // one resident instance; a second start just wakes it
    let lock = File::options().create(true).truncate(false).write(true).open(rt.join("lock")).expect("lock file");
    if lock.try_lock().is_err() {
        if let Ok(mut s) = UnixStream::connect(config::socket_path()) {
            let _ = writeln!(s, "show {} 0", config::stamp_ns());
        }
        return glib::ExitCode::SUCCESS;
    }

    // the store loads while GTK starts
    let opener = std::thread::spawn(|| Engine::open(&config::store_dir()));
    let _ = std::fs::remove_file(config::socket_path());
    let listener = UnixListener::bind(config::socket_path()).expect("bind the wake socket");

    let app = adw::Application::builder().application_id(APP_ID).flags(gio::ApplicationFlags::NON_UNIQUE).build();
    let state: Rc<RefCell<Option<Rc<Ui>>>> = Rc::default();
    let opener = RefCell::new(Some(opener));
    let listener = RefCell::new(Some(listener));
    let hold = RefCell::new(None);
    let st = state.clone();
    app.connect_startup(|_| trace("gtk_startup_done"));
    app.connect_activate(move |app| {
        trace("activate");
        if let Some(ui) = st.borrow().clone() {
            reactivate(&ui, None);
            return;
        }
        *hold.borrow_mut() = Some(app.hold());
        let engine = match opener.borrow_mut().take().expect("opened once").join() {
            Ok(Ok(e)) => Arc::new(e),
            Ok(Err(e)) => panic!("omacatch: cannot open the note store: {e}"),
            Err(_) => panic!("omacatch: the store thread failed to start"),
        };
        trace("store_joined");
        let ui = build(app, engine);
        trace("window_built");
        *st.borrow_mut() = Some(ui.clone());
        if let Some(l) = listener.borrow_mut().take() {
            listen(&ui, l);
        }
        let bench_exit = std::env::var_os("OMACATCH_BENCH_EXIT").is_some();
        let ui2 = ui.clone();
        reactivate(&ui, None);
        after_next_paint(&ui.window, move || {
            trace("first_paint");
            let main_ms = started.elapsed().as_secs_f64() * 1e3;
            let exec_ms = t0.map(|t| (config::stamp_ns().saturating_sub(t)) as f64 / 1e6);
            if bench_exit {
                println!("cold_main_to_painted {main_ms:.2} ms");
                if let Some(ms) = exec_ms {
                    println!("cold_exec_to_painted {ms:.2} ms");
                }
                std::process::exit(0);
            }
            let _ = ui2;
        });
    });
    trace("run");
    app.run_with_args::<&str>(&[])
}

fn build(app: &adw::Application, engine: Arc<Engine>) -> Rc<Ui> {
    let cfg = config::load();
    let ui_cfg = cfg.get("ui").and_then(|v| v.as_object()).cloned().unwrap_or_default();
    trace("config_loaded");

    let buffer = gtk::TextBuffer::new(None);
    let view = gtk::TextView::builder()
        .buffer(&buffer)
        .wrap_mode(gtk::WrapMode::WordChar)
        .top_margin(24)
        .bottom_margin(24)
        .left_margin(8)
        .right_margin(8)
        .editable(false)
        .css_classes(["editor"])
        .build();
    let scroller = gtk::ScrolledWindow::builder().child(&view).vexpand(true).hscrollbar_policy(gtk::PolicyType::Never).build();
    let width = ui_cfg.get("column_width").and_then(|v| v.as_i64()).unwrap_or(740).clamp(360, 1600) as i32;
    let pills = pills::build();
    let editor = gtk::Box::builder().orientation(gtk::Orientation::Vertical).build();
    editor.append(&pills.root);
    editor.append(&scroller);
    let column = adw::Clamp::builder().maximum_size(width).child(&editor).hexpand(true).css_classes(["text-column"]).build();
    styler::install(&buffer);
    let sidebar = sidebar::build();
    let palette = palette::build();
    let body = gtk::Box::builder().orientation(gtk::Orientation::Horizontal).vexpand(true).build();
    body.append(&sidebar.root);
    body.append(&column);
    let overlay = gtk::Overlay::builder().child(&body).vexpand(true).build();
    overlay.add_overlay(&palette.root);
    trace("widgets_built");

    let chars = gtk::Label::builder().label("0 chars").xalign(0.0).hexpand(true).build();
    let sync_state = gtk::Label::builder().label(if config::sync_config(&cfg).is_some() { "" } else { "local only" }).xalign(1.0).build();
    let status = gtk::Box::builder().orientation(gtk::Orientation::Horizontal).css_classes(["statusbar"]).build();
    status.append(&chars);
    status.append(&sync_state);

    let header = adw::HeaderBar::builder().title_widget(&adw::WindowTitle::new("Omacatch", "")).build();
    let new_btn = gtk::Button::builder().icon_name("document-new-symbolic").tooltip_text("New note (Ctrl+N)").build();
    header.pack_start(&new_btn);

    let root = gtk::Box::builder().orientation(gtk::Orientation::Vertical).css_classes(["main"]).build();
    root.append(&header);
    root.append(&overlay);
    root.append(&status);

    let window = adw::ApplicationWindow::builder().application(app).title("Omacatch").default_width(1000).default_height(700).content(&root).build();
    window.connect_realize(|_| trace("window_realized"));
    window.connect_map(|_| trace("window_mapped"));
    trace("window_created");
    let theme = theme::install(&gtk::prelude::WidgetExt::display(&window), ui_cfg.clone());
    trace("theme_installed");

    let (sync_tx, sync_rx) = async_channel::bounded::<net::Event>(net::EVENT_QUEUE);
    let syncer = config::sync_config(&cfg).map(|sc| {
        net::Syncer::start(engine.clone(), sc, move |ev| {
            let _ = sync_tx.send_blocking(ev);
        })
    });
    trace("syncer_started");

    let ui = Rc::new(Ui {
        window,
        view,
        buffer,
        chars,
        engine,
        note: RefCell::new(None),
        loading: Cell::new(false),
        timeout: Cell::new(launch::timeout_from_config(ui_cfg.get("new_note_after_seconds"))),
        hypr: if std::env::var_os("OMACATCH_UNMAP").is_some() { None } else { hypr::Hypr::detect() },
        address: RefCell::new(None),
        parked: Cell::new(false),
        sidebar,
        pills,
        palette,
        dirty: Cell::new(None),
        sync_state,
        _syncer: syncer,
        _theme: theme,
    });
    wire(&ui, &new_btn);
    sidebar::wire(&ui);
    pills::wire(&ui);
    palette::wire(&ui);
    trace("wired");
    let u = ui.clone();
    glib::spawn_future_local(async move {
        while let Ok(ev) = sync_rx.recv().await {
            sync_event(&u, ev);
        }
    });
    ui
}

/// Show what a sync did: the status line (with what is still waiting when offline), remote
/// text for the open note, and a list redraw when notes arrived or changed.
fn sync_event(ui: &Rc<Ui>, ev: net::Event) {
    let tip = match &ev {
        net::Event::Offline(e) => format!("last error: {e}"),
        _ => glib::DateTime::now_local().and_then(|t| t.format("last sync %H:%M:%S")).map(|t| t.to_string()).unwrap_or_default(),
    };
    ui.sync_state.set_tooltip_text(Some(&tip));
    if let net::Event::Synced(s) = &ev {
        if s.open_changed {
            adopt_incoming(ui);
        }
        if s.created + s.updated + s.conflicted > 0 {
            sidebar::refresh(ui);
        }
    }
    let rx = ask(&ui.engine, |c| c.unsynced());
    let u = ui.clone();
    glib::spawn_future_local(async move {
        if let Ok(waiting) = rx.recv().await {
            u.sync_state.set_label(&net::describe(&ev, waiting));
        }
    });
}

fn wire(ui: &Rc<Ui>, new_btn: &gtk::Button) {
    // every buffer change is one splice, journaled off this thread
    let u = ui.clone();
    ui.buffer.connect_insert_text(move |_, at, text| {
        styler::mark(&u.dirty, at.line(), at.line() + text.matches('\n').count() as i32);
        if let (false, Some(id)) = (u.loading.get(), u.note.borrow().clone()) {
            u.engine.op(Op::Splice { id, at: now(), pos: at.offset() as u32, del: 0, text: text.to_string() });
        }
    });
    let u = ui.clone();
    ui.buffer.connect_delete_range(move |_, start, end| {
        styler::mark(&u.dirty, start.line().min(end.line()), start.line().min(end.line()));
        if let (false, Some(id)) = (u.loading.get(), u.note.borrow().clone()) {
            let (a, b) = (start.offset().min(end.offset()), start.offset().max(end.offset()));
            u.engine.op(Op::Splice { id, at: now(), pos: a as u32, del: (b - a) as u32, text: String::new() });
        }
    });
    let u = ui.clone();
    ui.buffer.connect_changed(move |b| {
        u.chars.set_label(&format!("{} chars", b.char_count()));
        if let Some((first, last)) = u.dirty.take() {
            styler::restyle(b, first, last);
        }
        if !u.loading.get() {
            sidebar::refresh_soon(&u);
        }
    });

    let u = ui.clone();
    ui.window.connect_close_request(move |w| {
        palette::close(&u);
        if !park(&u) {
            w.set_visible(false);
            // The surface is gone; Hyprland gives the next map a new address.
            *u.address.borrow_mut() = None;
        }
        u.engine.exec(|c| {
            c.purge_untyped(None);
        });
        glib::Propagation::Stop
    });

    let u = ui.clone();
    new_btn.connect_clicked(move |_| new_note(&u));

    let keys = gtk::EventControllerKey::new();
    let u = ui.clone();
    keys.connect_key_pressed(move |_, key, _, mods| {
        use gtk::gdk::Key;
        use palette::Cmd;
        let ctrl = mods.contains(gtk::gdk::ModifierType::CONTROL_MASK);
        let cmd = match key {
            Key::Escape if palette::is_open(&u) => {
                palette::close(&u);
                return glib::Propagation::Stop;
            }
            Key::Escape => {
                u.window.close();
                return glib::Propagation::Stop;
            }
            Key::w if ctrl => {
                u.window.close();
                return glib::Propagation::Stop;
            }
            Key::k if ctrl => {
                palette::open(&u);
                return glib::Propagation::Stop;
            }
            Key::n if ctrl => Cmd::NewNote,
            Key::_1 if ctrl => Cmd::ToggleList,
            Key::f if ctrl => Cmd::Search,
            Key::q if ctrl => Cmd::Quit,
            _ => return glib::Propagation::Proceed,
        };
        palette::run_cmd(&u, cmd);
        glib::Propagation::Stop
    });
    ui.window.add_controller(keys);
}

fn new_note(ui: &Rc<Ui>) {
    open_launched(ui, Some(0), None);
    sidebar::refresh(ui);
}

fn quit(ui: &Ui) {
    ui.engine.flush();
    std::process::exit(0);
}

/// Open a note picked from the list or the palette.
fn open_note(ui: &Rc<Ui>, id: String) {
    let rx = ask(&ui.engine, move |c| c.open_note(&id));
    let u = ui.clone();
    glib::spawn_future_local(async move {
        if let Ok(Some(note)) = rx.recv().await {
            show_note(&u, note);
            u.view.grab_focus();
        }
    });
}

/// Put `note` in the editor (the buffer is refilled only for a different note), cursor at the end.
fn show_note(ui: &Rc<Ui>, note: Note) {
    if ui.note.borrow().as_deref() != Some(note.id.as_str()) {
        ui.loading.set(true);
        ui.buffer.set_text(&note.content);
        ui.loading.set(false);
        *ui.note.borrow_mut() = Some(note.id);
    }
    pills::set(ui, note.tags);
    ui.view.set_editable(true);
    ui.buffer.place_cursor(&ui.buffer.end_iter());
}

/// Launch-to-type: show the window now, then put the note the store picks into it.
fn reactivate(ui: &Rc<Ui>, reply: Option<(UnixStream, u128)>) {
    let handled = Instant::now();
    if ui.address.borrow().is_none() {
        // Resolve once while the address is unknown: covers a windowrule-parked
        // first map and recovery after a failed unpark. The compositor's answer
        // is trusted over the flag, and steady-state wakes pay nothing.
        if let Some(w) = ui.hypr.as_ref().and_then(|h| h.own_window()) {
            *ui.address.borrow_mut() = Some(w.address);
            ui.parked.set(w.workspace == hypr::PARK);
        }
    }
    if !(ui.parked.get() && unpark(ui)) {
        *ui.address.borrow_mut() = None; // a new map gets a new surface address
        ui.window.present();
    }
    let presented = handled.elapsed();
    ui.view.grab_focus();
    open_launched(ui, ui.timeout.get(), reply.map(|(s, t0)| (s, t0, handled, presented)));
}

type Reply = (UnixStream, u128, Instant, Duration);

/// Park the window on Hyprland's special workspace; false when that leaves it on
/// screen — the caller then hides it by unmapping. A move onto a special
/// workspace a monitor is showing hides nothing, and `h.park` verifies the
/// window really arrived instead of trusting the "ok" reply.
fn park(ui: &Ui) -> bool {
    let parked = try_park(ui);
    ui.parked.set(parked); // one flag-write site: every false path unmaps, so it cannot stay stale-true
    parked
}

fn try_park(ui: &Ui) -> bool {
    let Some(h) = &ui.hypr else { return false };
    if h.special_shown(hypr::PARK) {
        return false;
    }
    if ui.address.borrow().is_none() {
        *ui.address.borrow_mut() = h.own_window().map(|w| w.address);
    }
    if ui.address.borrow().as_deref().is_some_and(|a| h.park(a)) {
        return true;
    }
    // The cached address can be stale after a remap: re-resolve once.
    match h.own_window() {
        Some(w) => {
            let parked = h.park(&w.address);
            *ui.address.borrow_mut() = Some(w.address);
            parked
        }
        None => false,
    }
}

fn unpark(ui: &Ui) -> bool {
    let ok = match (&ui.hypr, ui.address.borrow().as_deref()) {
        (Some(h), Some(a)) => h.unpark(a) && h.workspace_of(a).as_deref() != Some(hypr::PARK),
        _ => false,
    };
    if ok {
        ui.parked.set(false);
    }
    ok
}

/// Remote text arrived for the note on screen: put it in the buffer first, then let the store
/// apply it, so every edit the store receives was made against text the editor showed. If the
/// buffer holds text the store had not seen at merge time (or both sides edited), that text is
/// kept as a conflict copy.
fn adopt_incoming(ui: &Rc<Ui>) {
    let (tx, rx) = async_channel::bounded(1);
    ui.engine.exec(move |c| {
        let _ = tx.send_blocking(c.incoming.take());
    });
    let u = ui.clone();
    glib::spawn_future_local(async move {
        let Ok(Some(inc)) = rx.recv().await else { return };
        if u.note.borrow().as_deref() != Some(inc.id.as_str()) {
            return; // the editor moved to another note; the next pull merges it normally
        }
        let (start, end) = u.buffer.bounds();
        let text = u.buffer.text(&start, &end, true).to_string();
        let keep = (inc.conflict || text != inc.local_at_merge).then_some(text);
        let cursor = u.buffer.cursor_position();
        u.loading.set(true);
        u.buffer.set_text(&inc.content);
        u.loading.set(false);
        u.buffer.place_cursor(&u.buffer.iter_at_offset(cursor.min(u.buffer.char_count())));
        u.engine.exec(move |c| sync::adopt(c, &inc, keep));
    });
}

fn open_launched(ui: &Rc<Ui>, timeout: Timeout, reply: Option<Reply>) {
    let (tx, rx) = async_channel::bounded::<Note>(1);
    ui.engine.exec(move |c| {
        let note = c.launch(timeout);
        c.open = Some(note.id.clone());
        let _ = tx.send_blocking(note);
    });
    let u = ui.clone();
    glib::spawn_future_local(async move {
        let Ok(note) = rx.recv().await else { return };
        trace("note_ready");
        show_note(&u, note);
        u.view.grab_focus();
        if let Some((mut stream, t0, handled, presented)) = reply {
            let note_ready = handled.elapsed();
            u.window.queue_draw();
            after_next_paint(&u.window, move || {
                let us = config::stamp_ns().saturating_sub(t0) as f64 / 1e3;
                let queued = us - handled.elapsed().as_secs_f64() * 1e6;
                let _ = writeln!(
                    stream,
                    "painted {us:.0} us after the request: socket+queue {queued:.0}, present() {:.0}, note ready {:.0}, to painted {:.0} us",
                    presented.as_secs_f64() * 1e6,
                    note_ready.as_secs_f64() * 1e6,
                    handled.elapsed().as_secs_f64() * 1e6,
                );
            });
        }
    });
}

/// The launcher's requests (`show <unix-ns> <wait>`), accepted on a small thread and handed to
/// the main loop.
fn listen(ui: &Rc<Ui>, listener: UnixListener) {
    let (tx, rx) = async_channel::unbounded::<(UnixStream, u128, bool, bool)>();
    std::thread::Builder::new()
        .name("omacatch-wake".into())
        .spawn(move || {
            let _ = listener.set_nonblocking(false);
            for stream in listener.incoming().flatten() {
                let _ = stream.set_read_timeout(Some(Duration::from_millis(50)));
                let mut line = String::new();
                let _ = BufReader::new(&stream).read_line(&mut line);
                let mut parts = line.split_whitespace();
                match parts.next() {
                    Some("show") => {
                        let t0 = parts.next().and_then(|v| v.parse().ok()).unwrap_or_else(config::stamp_ns);
                        let wait = parts.next() == Some("1");
                        let _ = tx.send_blocking((stream, t0, wait, true));
                    }
                    Some("hide") => {
                        let _ = tx.send_blocking((stream, 0, false, false));
                    }
                    _ => {}
                }
            }
        })
        .expect("spawn the wake thread");
    let u = ui.clone();
    glib::spawn_future_local(async move {
        while let Ok((stream, t0, wait, show)) = rx.recv().await {
            if show {
                reactivate(&u, wait.then_some((stream, t0)));
            } else {
                u.window.close();
            }
        }
    });
}

/// Run `f` once, right after the window's next painted frame.
fn after_next_paint(window: &adw::ApplicationWindow, f: impl FnOnce() + 'static) {
    let f = Rc::new(RefCell::new(Some(f)));
    let hook = move |clock: &gtk::gdk::FrameClock| {
        let handler: Rc<RefCell<Option<glib::SignalHandlerId>>> = Rc::default();
        let h = handler.clone();
        let f = f.clone();
        let id = clock.connect_after_paint(move |clock| {
            if let Some(f) = f.borrow_mut().take() {
                f();
            }
            if let Some(id) = h.borrow_mut().take() {
                clock.disconnect(id);
            }
        });
        *handler.borrow_mut() = Some(id);
    };
    match window.frame_clock() {
        Some(clock) => hook(&clock),
        None => {
            let once = Rc::new(Cell::new(false));
            window.connect_map(move |w| {
                if !once.replace(true)
                    && let Some(clock) = w.frame_clock()
                {
                    hook(&clock);
                }
            });
        }
    }
}

/// Drives the real window on an isolated display (bench/ui-test.sh): typing styles only what
/// Markdown marks, tags and folder moves reach the store, and the palette runs commands.
#[cfg(test)]
mod ui_tests {
    use super::*;
    use omacatch_core::model::Folder;

    fn until(what: &str, mut done: impl FnMut() -> bool) {
        let started = Instant::now();
        while !done() {
            assert!(started.elapsed() < Duration::from_secs(5), "timed out waiting for {what}");
            glib::MainContext::default().iteration(false);
            std::thread::sleep(Duration::from_millis(1));
        }
    }

    fn rows(ui: &Ui) -> i32 {
        (0..).find(|&i| ui.sidebar.list.row_at_index(i).is_none()).unwrap()
    }

    fn has_tag(ui: &Ui, line: i32, offset: i32, tag: &str) -> bool {
        let it = ui.buffer.iter_at_line_offset(line, offset).expect("in the buffer");
        it.tags().iter().any(|t| t.name().as_deref() == Some(tag))
    }

    #[gtk::test]
    fn capture_style_tag_file_and_palette() {
        let dir = std::env::temp_dir().join(format!("omacatch-ui-{}", omacatch_core::model::new_id()));
        let engine = Arc::new(Engine::open(&dir).unwrap());
        let app = adw::Application::builder().application_id("com.omarchy.OmacatchTest").flags(gio::ApplicationFlags::NON_UNIQUE).build();
        let ui = build(&app, engine.clone());
        ui.window.present();

        open_launched(&ui, Some(0), None);
        until("the launched note", || ui.view.is_editable());
        let id = ui.note.borrow().clone().unwrap();
        let content = |id: &str| {
            let id = id.to_string();
            engine.call(move |c| c.note(&id).cloned().unwrap())
        };

        ui.buffer.insert_at_cursor("# Title\nplain **bold** text");
        assert!(has_tag(&ui, 0, 3, "mk-heading"));
        assert!(has_tag(&ui, 1, 9, "mk-strong"));
        assert!(!has_tag(&ui, 1, 1, "mk-strong"), "plain text stays plain");
        ui.buffer.insert(&mut ui.buffer.iter_at_line_offset(1, 0).unwrap(), "# ");
        assert!(has_tag(&ui, 1, 3, "mk-heading"), "the edited line was restyled");
        assert_eq!(content(&id).content, "# Title\n# plain **bold** text");

        ui.pills.entry.set_text("work, home");
        ui.pills.entry.emit_activate();
        until("the tags in the store", || content(&id).tags == ["home", "work"]);

        palette::run_cmd(&ui, palette::Cmd::ToggleList);
        until("the list row", || ui.sidebar.list.row_at_index(0).is_some());
        sidebar::act_on(&ui, id.clone(), sidebar::NoteAct::Archive);
        until("the archive move", || content(&id).folder == Folder::Archive);
        until("the inbox to empty", || ui.sidebar.list.row_at_index(0).is_none());

        palette::open(&ui);
        assert!(palette::is_open(&ui));
        ui.palette_entry().set_text("new note");
        until("the palette filter", || ui.palette_first().as_deref() == Some("New note"));
        ui.palette_entry().emit_activate();
        assert!(!palette::is_open(&ui));
        until("a fresh note", || ui.note.borrow().as_deref().is_some_and(|n| n != id));
        assert_eq!(ui.buffer.char_count(), 0);

        sync_event(&ui, net::Event::Offline("connection refused".into()));
        until("the offline status", || ui.sync_state.label() == "offline, 2 notes waiting to sync");
        assert_eq!(ui.sync_state.tooltip_text().as_deref(), Some("last error: connection refused"));

        // a note merged in by sync shows up in the open list without any user action
        let before = rows(&ui);
        engine.op(Op::Create { id: "remote".into(), at: now(), folder: Folder::Inbox });
        engine.op(Op::Replace { id: "remote".into(), at: now(), content: "from the phone".into() });
        let merged = omacatch_core::sync::Summary { created: 1, updated: 0, conflicted: 0, open_changed: false };
        sync_event(&ui, net::Event::Synced(merged));
        until("the merged note in the list", || rows(&ui) == before + 1);
        until("the synced status", || ui.sync_state.label() == "synced");
    }
}

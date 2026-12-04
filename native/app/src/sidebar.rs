//! The note list: search field, Inbox / Archive / Trash views and the rows. Rows come from the
//! store thread; a newer query's answer replaces an older one, a stale answer is dropped.
//! Bare keys act only while the list has focus: j/k move, Enter opens, f flags, e archives
//! (or brings back to the inbox), Delete trashes.

use std::cell::{Cell, RefCell};
use std::rc::Rc;

use gtk::glib;
use gtk::prelude::*;
use omacatch_core::engine::Row;
use omacatch_core::model::{Folder, Op};

use crate::{Ui, ask, open_note};

const ROWS: usize = 300;

pub struct Sidebar {
    pub root: gtk::Box,
    pub search: gtk::SearchEntry,
    pub list: gtk::ListBox,
    views: Vec<(gtk::ToggleButton, Folder)>,
    pub folder: Cell<Folder>,
    rows: RefCell<Vec<Row>>,
    generation: Cell<u64>,
    refresh_queued: Cell<bool>,
}

#[derive(Clone, Copy)]
pub enum NoteAct {
    /// Archive, or back to the inbox when already archived.
    Archive,
    Trash,
    Restore,
    Flag,
}

pub fn build() -> Sidebar {
    let search = gtk::SearchEntry::builder().placeholder_text("Search notes").build();
    let switcher = gtk::Box::builder().orientation(gtk::Orientation::Horizontal).css_classes(["linked", "views"]).homogeneous(true).build();
    let mut views = Vec::new();
    for (label, folder) in [("Inbox", Folder::Inbox), ("Archive", Folder::Archive), ("Trash", Folder::Trash)] {
        let b = gtk::ToggleButton::builder().label(label).active(folder == Folder::Inbox).build();
        if let Some((first, _)) = views.first() {
            b.set_group(Some(first));
        }
        switcher.append(&b);
        views.push((b, folder));
    }
    let list = gtk::ListBox::builder().selection_mode(gtk::SelectionMode::Browse).css_classes(["notelist"]).build();
    let scroller = gtk::ScrolledWindow::builder().child(&list).vexpand(true).hscrollbar_policy(gtk::PolicyType::Never).build();
    let root = gtk::Box::builder().orientation(gtk::Orientation::Vertical).spacing(6).width_request(280).visible(false).css_classes(["sidebar"]).build();
    root.append(&search);
    root.append(&switcher);
    root.append(&scroller);
    Sidebar {
        root,
        search,
        list,
        views,
        folder: Cell::new(Folder::Inbox),
        rows: RefCell::default(),
        generation: Cell::new(0),
        refresh_queued: Cell::new(false),
    }
}

pub fn wire(ui: &Rc<Ui>) {
    let s = &ui.sidebar;
    let u = ui.clone();
    s.search.connect_search_changed(move |_| refresh(&u));
    for (b, folder) in &s.views {
        let (u, folder) = (ui.clone(), *folder);
        b.connect_toggled(move |b| {
            if b.is_active() {
                u.sidebar.folder.set(folder);
                refresh(&u);
            }
        });
    }
    let u = ui.clone();
    s.list.connect_row_activated(move |_, row| {
        if let Some(id) = u.sidebar.rows.borrow().get(row.index() as usize).map(|r| r.id.clone()) {
            open_note(&u, id);
        }
    });
    let keys = gtk::EventControllerKey::new();
    let u = ui.clone();
    keys.connect_key_pressed(move |_, key, _, mods| {
        if !mods.is_empty() && mods != gtk::gdk::ModifierType::SHIFT_MASK {
            return glib::Propagation::Proceed;
        }
        let s = &u.sidebar;
        let step = |d: i32| {
            let i = s.list.selected_row().map_or(-1, |r| r.index()) + d;
            if let Some(r) = s.list.row_at_index(i.max(0)) {
                s.list.select_row(Some(&r));
                r.grab_focus();
            }
        };
        use gtk::gdk::Key;
        let act = match key {
            Key::j | Key::Down | Key::k | Key::Up => {
                step(if matches!(key, Key::j | Key::Down) { 1 } else { -1 });
                return glib::Propagation::Stop;
            }
            Key::f => NoteAct::Flag,
            Key::e => NoteAct::Archive,
            Key::Delete | Key::BackSpace if s.folder.get() == Folder::Trash => NoteAct::Restore,
            Key::Delete | Key::BackSpace => NoteAct::Trash,
            _ => return glib::Propagation::Proceed,
        };
        if let Some(id) = selected(&u) {
            act_on(&u, id, act);
        }
        glib::Propagation::Stop
    });
    s.list.add_controller(keys);
}

pub fn selected(ui: &Ui) -> Option<String> {
    let i = ui.sidebar.list.selected_row()?.index();
    ui.sidebar.rows.borrow().get(i as usize).map(|r| r.id.clone())
}

pub fn toggle(ui: &Rc<Ui>, show: bool) {
    ui.sidebar.root.set_visible(show);
    if show {
        refresh(ui);
    } else {
        ui.view.grab_focus();
    }
}

pub fn show_folder(ui: &Rc<Ui>, folder: Folder) {
    if let Some((b, _)) = ui.sidebar.views.iter().find(|(_, f)| *f == folder) {
        b.set_active(true);
    }
    toggle(ui, true);
    ui.sidebar.list.grab_focus();
}

/// Move, trash, restore or flag one note on the store thread, then redraw the list.
pub fn act_on(ui: &Rc<Ui>, id: String, act: NoteAct) {
    ui.engine.exec(move |c| {
        let Some(n) = c.note(&id) else { return };
        let op = match act {
            NoteAct::Archive => Op::Move { folder: if n.folder == Folder::Archive { Folder::Inbox } else { Folder::Archive }, id },
            NoteAct::Trash => Op::Move { id, folder: Folder::Trash },
            NoteAct::Restore => Op::Move { id, folder: Folder::Inbox },
            NoteAct::Flag => Op::Flag { flagged: !n.flagged, flag_type: n.flag_type, id },
        };
        c.apply(op);
    });
    refresh(ui);
}

/// Refresh after typing settles (titles change), only while the list is on screen.
pub fn refresh_soon(ui: &Rc<Ui>) {
    if !ui.sidebar.root.is_visible() || ui.sidebar.refresh_queued.replace(true) {
        return;
    }
    let u = ui.clone();
    glib::timeout_add_local_once(std::time::Duration::from_millis(400), move || {
        u.sidebar.refresh_queued.set(false);
        refresh(&u);
    });
}

pub fn refresh(ui: &Rc<Ui>) {
    let s = &ui.sidebar;
    if !s.root.is_visible() {
        return;
    }
    let generation = s.generation.get() + 1;
    s.generation.set(generation);
    let (query, folder) = (s.search.text().to_string(), s.folder.get());
    let rx = ask(&ui.engine, move |c| if query.trim().is_empty() { c.list(Some(folder), ROWS) } else { c.search(&query, Some(folder), ROWS) });
    let u = ui.clone();
    glib::spawn_future_local(async move {
        let Ok(rows) = rx.recv().await else { return };
        if u.sidebar.generation.get() == generation {
            fill(&u, rows);
        }
    });
}

fn fill(ui: &Ui, rows: Vec<Row>) {
    let s = &ui.sidebar;
    let keep = selected(ui).or_else(|| ui.note.borrow().clone());
    s.list.remove_all();
    let mut pick = None;
    for (i, r) in rows.iter().enumerate() {
        let line = gtk::Box::builder().orientation(gtk::Orientation::Horizontal).spacing(6).build();
        let title = if r.title.is_empty() { "Untitled" } else { &r.title };
        line.append(&gtk::Label::builder().label(title).xalign(0.0).hexpand(true).ellipsize(gtk::pango::EllipsizeMode::End).build());
        if r.flagged {
            line.append(&gtk::Image::from_icon_name("emblem-important-symbolic"));
        }
        s.list.append(&line);
        if keep.as_deref() == Some(r.id.as_str()) {
            pick = Some(i as i32);
        }
    }
    if let Some(row) = s.list.row_at_index(pick.unwrap_or(0)) {
        s.list.select_row(Some(&row));
    }
    *s.rows.borrow_mut() = rows;
}

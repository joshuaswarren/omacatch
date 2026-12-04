//! Command palette (Ctrl+K): one fuzzy list of commands and notes, drawn as an overlay in the
//! window (no new surface, so it opens at frame speed). Enter runs the selected entry,
//! Up/Down move, Escape closes.

use std::cell::RefCell;
use std::rc::Rc;

use gtk::glib;
use gtk::prelude::*;
use omacatch_core::fuzzy::rank;
use omacatch_core::model::Folder;

use crate::sidebar::{self, NoteAct};
use crate::{Ui, ask, open_note};

const SHOWN: usize = 40;

#[derive(Clone, Copy)]
pub enum Cmd {
    NewNote,
    ToggleList,
    Search,
    AddTag,
    Archive,
    Trash,
    Restore,
    Flag,
    View(Folder),
    Quit,
}

const CMDS: [(Cmd, &str); 11] = [
    (Cmd::NewNote, "New note"),
    (Cmd::ToggleList, "Show or hide the note list"),
    (Cmd::Search, "Search notes"),
    (Cmd::AddTag, "Add a tag to this note"),
    (Cmd::Archive, "Archive this note (or back to the inbox)"),
    (Cmd::Trash, "Move this note to the trash"),
    (Cmd::Restore, "Move this note to the inbox"),
    (Cmd::Flag, "Flag or unflag this note"),
    (Cmd::View(Folder::Archive), "Show the archive"),
    (Cmd::View(Folder::Trash), "Show the trash"),
    (Cmd::Quit, "Quit Omacatch"),
];

#[derive(Clone)]
enum Item {
    Cmd(Cmd),
    Note(String),
}

pub struct Palette {
    pub root: gtk::Box,
    entry: gtk::SearchEntry,
    list: gtk::ListBox,
    items: RefCell<Vec<(Item, String)>>,
    shown: RefCell<Vec<Item>>,
}

pub fn build() -> Palette {
    let entry = gtk::SearchEntry::builder().placeholder_text("Command or note").build();
    let list = gtk::ListBox::builder().selection_mode(gtk::SelectionMode::Browse).build();
    let scroller = gtk::ScrolledWindow::builder().child(&list).max_content_height(360).propagate_natural_height(true).hscrollbar_policy(gtk::PolicyType::Never).build();
    let root = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(6)
        .width_request(520)
        .halign(gtk::Align::Center)
        .valign(gtk::Align::Start)
        .margin_top(48)
        .visible(false)
        .css_classes(["palette"])
        .build();
    root.append(&entry);
    root.append(&scroller);
    Palette { root, entry, list, items: RefCell::default(), shown: RefCell::default() }
}

pub fn wire(ui: &Rc<Ui>) {
    let p = &ui.palette;
    let u = ui.clone();
    p.entry.connect_search_changed(move |_| filter(&u));
    let u = ui.clone();
    p.entry.connect_activate(move |_| {
        let i = u.palette.list.selected_row().map_or(0, |r| r.index());
        let item = u.palette.shown.borrow().get(i as usize).cloned();
        if let Some(item) = item {
            run(&u, item);
        }
    });
    let u = ui.clone();
    p.list.connect_row_activated(move |_, row| {
        let item = u.palette.shown.borrow().get(row.index() as usize).cloned();
        if let Some(item) = item {
            run(&u, item);
        }
    });
    let keys = gtk::EventControllerKey::new();
    let u = ui.clone();
    keys.connect_key_pressed(move |_, key, _, _| {
        use gtk::gdk::Key;
        let d = match key {
            Key::Down => 1,
            Key::Up => -1,
            Key::Escape => {
                close(&u);
                return glib::Propagation::Stop;
            }
            _ => return glib::Propagation::Proceed,
        };
        let list = &u.palette.list;
        let i = list.selected_row().map_or(0, |r| r.index()) + d;
        if let Some(r) = list.row_at_index(i.max(0)) {
            list.select_row(Some(&r));
        }
        glib::Propagation::Stop
    });
    p.entry.add_controller(keys);
}

pub fn is_open(ui: &Ui) -> bool {
    ui.palette.root.is_visible()
}

pub fn open(ui: &Rc<Ui>) {
    let p = &ui.palette;
    p.entry.set_text("");
    p.root.set_visible(true);
    p.entry.grab_focus();
    *p.items.borrow_mut() = CMDS.iter().map(|(c, l)| (Item::Cmd(*c), (*l).to_string())).collect();
    filter(ui);
    let rx = ask(&ui.engine, |c| c.list(None, 1000).into_iter().filter(|r| r.folder != Folder::Trash).collect::<Vec<_>>());
    let u = ui.clone();
    glib::spawn_future_local(async move {
        let Ok(rows) = rx.recv().await else { return };
        let notes = rows.into_iter().filter(|r| !r.title.is_empty()).map(|r| (Item::Note(r.id), r.title));
        u.palette.items.borrow_mut().extend(notes);
        if is_open(&u) {
            filter(&u);
        }
    });
}

pub fn close(ui: &Ui) {
    ui.palette.root.set_visible(false);
    ui.view.grab_focus();
}

#[cfg(test)]
impl Ui {
    pub fn palette_entry(&self) -> &gtk::SearchEntry {
        &self.palette.entry
    }
    /// The first listed entry's text.
    pub fn palette_first(&self) -> Option<String> {
        let row = self.palette.list.row_at_index(0)?;
        Some(row.child()?.downcast::<gtk::Label>().ok()?.label().to_string())
    }
}

fn filter(ui: &Ui) {
    let p = &ui.palette;
    let query = p.entry.text();
    let labelled: Vec<((Item, String), String)> = p.items.borrow().iter().map(|(i, l)| ((i.clone(), l.clone()), l.clone())).collect();
    let ranked: Vec<(Item, String)> = rank(&query, labelled).into_iter().take(SHOWN).collect();
    p.list.remove_all();
    for (item, label) in &ranked {
        let text = match item {
            Item::Cmd(_) => label.clone(),
            Item::Note(_) => format!("Open: {label}"),
        };
        p.list.append(&gtk::Label::builder().label(text).xalign(0.0).ellipsize(gtk::pango::EllipsizeMode::End).build());
    }
    if let Some(r) = p.list.row_at_index(0) {
        p.list.select_row(Some(&r));
    }
    *p.shown.borrow_mut() = ranked.into_iter().map(|(i, _)| i).collect();
}

fn run(ui: &Rc<Ui>, item: Item) {
    close(ui);
    let cmd = match item {
        Item::Note(id) => return open_note(ui, id),
        Item::Cmd(c) => c,
    };
    run_cmd(ui, cmd);
}

pub fn run_cmd(ui: &Rc<Ui>, cmd: Cmd) {
    let current = ui.note.borrow().clone();
    let on_note = |act| {
        if let Some(id) = current.clone() {
            sidebar::act_on(ui, id, act);
        }
    };
    match cmd {
        Cmd::NewNote => crate::new_note(ui),
        Cmd::ToggleList => sidebar::toggle(ui, !ui.sidebar.root.is_visible()),
        Cmd::Search => {
            sidebar::toggle(ui, true);
            ui.sidebar.search.grab_focus();
        }
        Cmd::AddTag => {
            ui.pills.entry.grab_focus();
        }
        Cmd::Archive => on_note(NoteAct::Archive),
        Cmd::Trash => on_note(NoteAct::Trash),
        Cmd::Restore => on_note(NoteAct::Restore),
        Cmd::Flag => on_note(NoteAct::Flag),
        Cmd::View(f) => sidebar::show_folder(ui, f),
        Cmd::Quit => crate::quit(ui),
    }
}

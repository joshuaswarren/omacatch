//! The tag pill bar above the text: Enter adds the typed tags (comma-separated), Backspace on
//! the empty entry removes the last pill, clicking a pill removes it, Tab completes from the
//! tags in use. Each change is one `Op::Tag` to the store thread.

use std::cell::RefCell;
use std::rc::Rc;

use gtk::glib;
use gtk::prelude::*;
use omacatch_core::model::{Op, complete_tag, tag_names};

use crate::{Ui, ask};

pub struct Pills {
    pub root: gtk::Box,
    chips: gtk::Box,
    pub entry: gtk::Entry,
    tags: RefCell<Vec<String>>,
    known: RefCell<Vec<String>>,
}

pub fn build() -> Pills {
    let chips = gtk::Box::builder().orientation(gtk::Orientation::Horizontal).spacing(4).build();
    let entry = gtk::Entry::builder().placeholder_text("add tag").hexpand(true).css_classes(["tagentry"]).build();
    let root = gtk::Box::builder().orientation(gtk::Orientation::Horizontal).spacing(4).margin_top(8).margin_start(4).margin_end(4).css_classes(["pills"]).build();
    root.append(&chips);
    root.append(&entry);
    Pills { root, chips, entry, tags: RefCell::default(), known: RefCell::default() }
}

pub fn wire(ui: &Rc<Ui>) {
    let u = ui.clone();
    ui.pills.entry.connect_activate(move |e| {
        let names = tag_names(&e.text());
        e.set_text("");
        for name in names {
            set_tag(&u, name, true);
        }
    });
    let keys = gtk::EventControllerKey::new();
    let u = ui.clone();
    keys.connect_key_pressed(move |_, key, _, _| {
        let entry = &u.pills.entry;
        match key {
            gtk::gdk::Key::BackSpace if entry.text().is_empty() => {
                let last = u.pills.tags.borrow().last().cloned();
                if let Some(name) = last {
                    set_tag(&u, name, false);
                }
                glib::Propagation::Stop
            }
            gtk::gdk::Key::Tab => match complete_tag(&entry.text(), &u.pills.known.borrow()) {
                Some(text) => {
                    entry.set_text(&text);
                    entry.set_position(-1);
                    glib::Propagation::Stop
                }
                None => glib::Propagation::Proceed,
            },
            _ => glib::Propagation::Proceed,
        }
    });
    ui.pills.entry.add_controller(keys);
}

/// Show `tags` for the note now in the editor, and refresh the completion list.
pub fn set(ui: &Rc<Ui>, tags: Vec<String>) {
    *ui.pills.tags.borrow_mut() = tags;
    redraw(ui);
    let rx = ask(&ui.engine, |c| c.tags());
    let u = ui.clone();
    glib::spawn_future_local(async move {
        if let Ok(known) = rx.recv().await {
            *u.pills.known.borrow_mut() = known;
        }
    });
}

fn set_tag(ui: &Rc<Ui>, name: String, on: bool) {
    let Some(id) = ui.note.borrow().clone() else { return };
    {
        let mut tags = ui.pills.tags.borrow_mut();
        match (tags.binary_search(&name), on) {
            (Err(i), true) => tags.insert(i, name.clone()),
            (Ok(i), false) => {
                tags.remove(i);
            }
            _ => return,
        }
    }
    if on {
        let mut known = ui.pills.known.borrow_mut();
        if let Err(i) = known.binary_search(&name) {
            known.insert(i, name.clone());
        }
    }
    ui.engine.op(Op::Tag { id, name, on });
    redraw(ui);
}

fn redraw(ui: &Rc<Ui>) {
    let chips = &ui.pills.chips;
    while let Some(c) = chips.first_child() {
        chips.remove(&c);
    }
    for name in ui.pills.tags.borrow().iter() {
        let chip = gtk::Button::builder().label(name).css_classes(["tagpill"]).tooltip_text("Remove tag").build();
        let (u, name) = (ui.clone(), name.clone());
        chip.connect_clicked(move |_| set_tag(&u, name.clone(), false));
        chips.append(&chip);
    }
}

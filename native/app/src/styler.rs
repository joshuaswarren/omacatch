//! Live Markdown in the buffer: view-only TextTags from `markdown::spans`, applied to the lines
//! an edit touched (the insert and delete handlers record them), never the whole note.

use gtk::pango;
use gtk::prelude::*;
use omacatch_core::markdown::{Style, spans};

pub fn install(buffer: &gtk::TextBuffer) {
    let table = buffer.tag_table();
    for s in Style::ALL {
        let b = gtk::TextTag::builder().name(s.tag());
        let tag = match s {
            Style::Heading => b.weight(700).scale(1.15),
            Style::Strong => b.weight(700),
            Style::Emph => b.style(pango::Style::Italic),
            Style::Code => b.family("monospace"),
            Style::Link => b.underline(pango::Underline::Single),
            Style::Done => b.strikethrough(true),
            Style::Muted => b,
        }
        .build();
        table.add(&tag);
    }
}

/// Lines `first..=last` (clamped to the buffer) get fresh tags.
pub fn restyle(buffer: &gtk::TextBuffer, first: i32, last: i32) {
    for line in first.max(0)..=last.min(buffer.line_count() - 1) {
        let Some(start) = buffer.iter_at_line(line) else { continue };
        let mut end = start;
        if !end.ends_line() {
            end.forward_to_line_end();
        }
        buffer.remove_all_tags(&start, &end);
        let base = start.offset();
        for (a, b, s) in spans(&buffer.text(&start, &end, true)) {
            buffer.apply_tag_by_name(s.tag(), &buffer.iter_at_offset(base + a as i32), &buffer.iter_at_offset(base + b as i32));
        }
    }
}

/// Widen the pending dirty line range.
pub fn mark(dirty: &std::cell::Cell<Option<(i32, i32)>>, first: i32, last: i32) {
    dirty.set(Some(match dirty.get() {
        Some((a, b)) => (a.min(first), b.max(last)),
        None => (first, last),
    }));
}

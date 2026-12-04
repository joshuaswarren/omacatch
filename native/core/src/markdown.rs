//! Live Markdown styling, one line at a time. The editor restyles only the lines an edit
//! touched, so a keystroke never re-lexes the document. Same grammar as the Python editor:
//! headings, done tasks and bullet markers by line; **strong**, *emph*, `code` and [links](url)
//! inline (not inside headings). Offsets are chars within the line.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Style {
    Heading,
    Done,
    Muted,
    Strong,
    Emph,
    Code,
    Link,
}

impl Style {
    pub const ALL: [Style; 7] = [Style::Heading, Style::Done, Style::Muted, Style::Strong, Style::Emph, Style::Code, Style::Link];

    pub fn tag(self) -> &'static str {
        match self {
            Style::Heading => "mk-heading",
            Style::Done => "mk-done",
            Style::Muted => "mk-muted",
            Style::Strong => "mk-strong",
            Style::Emph => "mk-emph",
            Style::Code => "mk-code",
            Style::Link => "mk-link",
        }
    }
}

/// `(start, end, style)` char ranges for one line (no newline).
pub fn spans(line: &str) -> Vec<(usize, usize, Style)> {
    let c: Vec<char> = line.chars().collect();
    let n = c.len();
    let mut out = Vec::new();
    let indent = c.iter().take_while(|ch| ch.is_whitespace()).count();

    let hashes = c.iter().take_while(|&&ch| ch == '#').count();
    if (1..=6).contains(&hashes) && c.get(hashes).is_some_and(|ch| ch.is_whitespace()) {
        out.push((0, n, Style::Heading));
        return out;
    }
    let bullet = c.get(indent).is_some_and(|ch| matches!(ch, '-' | '*' | '+')) && c.get(indent + 1).is_some_and(|ch| ch.is_whitespace());
    if bullet {
        let after = indent + 1 + c[indent + 1..].iter().take_while(|ch| ch.is_whitespace()).count();
        let done = c.get(after) == Some(&'[') && matches!(c.get(after + 1), Some('x' | 'X')) && c.get(after + 2) == Some(&']');
        if done {
            out.push((0, n, Style::Done));
        } else {
            out.push((indent, after, Style::Muted));
        }
    }

    let mut i = 0;
    while i < n {
        if c[i] == '*' && c.get(i + 1) == Some(&'*') {
            if let Some(end) = find_pair(&c, i + 2, "**", 1) {
                out.push((i + 2, end, Style::Strong));
                i = end + 2;
                continue;
            }
        } else if c[i] == '*' && (i == 0 || c[i - 1] != '*') {
            // *emph*: no '*' or newline inside, closing '*' not followed by '*'
            let mut j = i + 1;
            while j < n && c[j] != '*' {
                j += 1;
            }
            if j < n && j > i + 1 && c.get(j + 1) != Some(&'*') {
                out.push((i + 1, j, Style::Emph));
                i = j + 1;
                continue;
            }
        } else if c[i] == '`' {
            if let Some(j) = (i + 1..n).find(|&j| c[j] == '`')
                && j > i + 1
            {
                out.push((i + 1, j, Style::Code));
                i = j + 1;
                continue;
            }
        } else if c[i] == '['
            && let Some(close) = (i + 1..n).find(|&j| c[j] == ']')
            && close > i + 1
            && c.get(close + 1) == Some(&'(')
            && let Some(paren) = (close + 2..n).find(|&j| c[j] == ')')
            && paren > close + 2
        {
            out.push((i + 1, close, Style::Link));
            i = paren + 1;
            continue;
        }
        i += 1;
    }
    out
}

/// The first `pat` at or after `from + min_len`.
fn find_pair(c: &[char], from: usize, pat: &str, min_len: usize) -> Option<usize> {
    let p: Vec<char> = pat.chars().collect();
    (from + min_len..=c.len().saturating_sub(p.len())).find(|&j| c[j..j + p.len()] == p[..])
}

#[cfg(test)]
mod tests {
    use super::*;
    use Style::*;

    #[test]
    fn line_grammar() {
        assert_eq!(spans("## Title with **bold**"), vec![(0, 22, Heading)]);
        assert_eq!(spans("#nospace"), vec![]);
        assert_eq!(spans("- [x] shipped"), vec![(0, 13, Done)]);
        assert_eq!(spans("  * item"), vec![(2, 4, Muted)]);
        assert_eq!(spans("a **b** c"), vec![(4, 5, Strong)]);
        assert_eq!(spans("a *b* c"), vec![(3, 4, Emph)]);
        assert_eq!(spans("run `ls -l` now"), vec![(5, 10, Code)]);
        assert_eq!(spans("see [docs](https://x.y) ok"), vec![(5, 9, Link)]);
        assert_eq!(spans("**"), vec![]);
        assert_eq!(spans("a ** b"), vec![]);
        assert_eq!(spans("é **ü**"), vec![(4, 5, Strong)], "char offsets, not bytes");
    }
}

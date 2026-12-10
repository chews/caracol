//! Engine token strings → UTF-8 text.
//!
//! `token_str_native` returns raw SentencePiece pieces: U+2581 marks a word
//! start (a space), and bytes the vocabulary has no piece for come as
//! `<0xNN>` byte tokens. A multi-byte character can span several of them, so
//! bytes are held until they form whole characters.

#[derive(Default)]
pub struct TokenText {
    pending: Vec<u8>,
}

impl TokenText {
    /// Adds one piece; returns the text that is now complete (may be empty).
    pub fn push(&mut self, piece: &str) -> String {
        match byte_token(piece) {
            Some(byte) => self.pending.push(byte),
            None => self
                .pending
                .extend_from_slice(piece.replace('\u{2581}', " ").as_bytes()),
        }
        self.drain_complete()
    }

    /// The rest at the end of the reply; broken bytes become U+FFFD.
    pub fn finish(&mut self) -> String {
        let out = String::from_utf8_lossy(&self.pending).into_owned();
        self.pending.clear();
        out
    }

    fn drain_complete(&mut self) -> String {
        let checked = std::str::from_utf8(&self.pending)
            .map(|_| ())
            .map_err(|e| (e.valid_up_to(), e.error_len()));
        match checked {
            Ok(()) => {
                let out = String::from_utf8(std::mem::take(&mut self.pending))
                    .expect("checked by from_utf8");
                out
            }
            // An invalid sequence (not just an unfinished one): give up on it.
            Err((_, Some(_))) => self.finish(),
            Err((valid, None)) => {
                let rest = self.pending.split_off(valid);
                let out = String::from_utf8(std::mem::replace(&mut self.pending, rest))
                    .expect("prefix checked by from_utf8");
                out
            }
        }
    }
}

/// Gemma 4's turn markers. The engine does not count `<turn|>` as EOS for
/// the gemma4:e2b file (measured), so the reply ends at either marker.
pub fn is_turn_marker(piece: &str) -> bool {
    piece == "<turn|>" || piece == "<|turn>"
}

/// `<0xE2>` → 0xE2.
fn byte_token(piece: &str) -> Option<u8> {
    let hex = piece.strip_prefix("<0x")?.strip_suffix('>')?;
    if hex.len() != 2 {
        return None;
    }
    u8::from_str_radix(hex, 16).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(pieces: &[&str]) -> (Vec<String>, String) {
        let mut t = TokenText::default();
        let parts: Vec<String> = pieces.iter().map(|p| t.push(p)).collect();
        let tail = t.finish();
        (parts, tail)
    }

    #[test]
    fn word_markers_become_spaces() {
        let (parts, tail) = run(&["Hello", "\u{2581}world", "!"]);
        assert_eq!(parts.concat(), "Hello world!");
        assert_eq!(tail, "");
    }

    #[test]
    fn byte_tokens_join_into_characters() {
        // U+1F40C SNAIL = F0 9F 90 8C, sent as four byte tokens.
        let (parts, tail) = run(&["A", "<0xF0>", "<0x9F>", "<0x90>", "<0x8C>", "B"]);
        assert_eq!(parts, vec!["A", "", "", "", "\u{1F40C}", "B"]);
        assert_eq!(tail, "");
    }

    #[test]
    fn unfinished_bytes_at_the_end_become_replacement() {
        let (parts, tail) = run(&["ok", "<0xE2>", "<0x82>"]);
        assert_eq!(parts.concat(), "ok");
        assert_eq!(tail, "\u{FFFD}");
    }

    #[test]
    fn invalid_bytes_do_not_block_the_stream() {
        let (parts, _) = run(&["<0xFF>", "x"]);
        assert_eq!(parts[0], "\u{FFFD}");
        assert_eq!(parts[1], "x");
    }

    #[test]
    fn turn_markers_end_a_reply() {
        assert!(is_turn_marker("<turn|>"));
        assert!(is_turn_marker("<|turn>"));
        assert!(!is_turn_marker("turn"));
        assert!(!is_turn_marker("<turn|>x"));
    }

    #[test]
    fn non_byte_angle_tokens_pass_through() {
        assert_eq!(byte_token("<0x0A>"), Some(10));
        assert_eq!(byte_token("<0x0A"), None);
        assert_eq!(byte_token("<0xZZ>"), None);
        assert_eq!(byte_token("<0x123>"), None);
        let (parts, _) = run(&["<b>"]);
        assert_eq!(parts[0], "<b>");
    }
}

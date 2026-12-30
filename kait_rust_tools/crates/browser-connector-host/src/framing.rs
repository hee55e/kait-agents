//! Chrome/Edge native messaging framing: a 32-bit length in native byte order, then UTF-8 JSON.
//!
//! <https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging#native-messaging-host-protocol>
//! The browser accepts at most 1 MB from a host. The extension only ever sends tiny requests
//! (`watch`, `ping`), so anything above [`MAX_INCOMING_FRAME`] is treated as a broken peer: the
//! stream cannot be resynchronised after a bad length, so the helper exits.

use std::io::{self, Read, Write};

/// Largest request the helper accepts from the extension.
pub const MAX_INCOMING_FRAME: usize = 64 * 1024;
/// Largest message a host may send to the browser.
pub const MAX_OUTGOING_FRAME: usize = 1024 * 1024;

#[derive(Debug)]
pub enum FrameError {
    /// The browser closed the pipe (the port was disconnected): the normal way to end.
    Eof,
    /// A length above [`MAX_INCOMING_FRAME`].
    TooLarge(usize),
    Io(io::Error),
}

impl std::fmt::Display for FrameError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            FrameError::Eof => write!(f, "end of input"),
            FrameError::TooLarge(len) => write!(f, "frame of {len} bytes is too large"),
            FrameError::Io(error) => write!(f, "{error}"),
        }
    }
}

fn read_full<R: Read>(reader: &mut R, buffer: &mut [u8]) -> Result<(), FrameError> {
    let mut filled = 0;
    while filled < buffer.len() {
        match reader.read(&mut buffer[filled..]) {
            Ok(0) => return Err(FrameError::Eof),
            Ok(count) => filled += count,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) if error.kind() == io::ErrorKind::BrokenPipe => return Err(FrameError::Eof),
            Err(error) => return Err(FrameError::Io(error)),
        }
    }
    Ok(())
}

/// One message from the extension (its JSON bytes).
pub fn read_frame<R: Read>(reader: &mut R) -> Result<Vec<u8>, FrameError> {
    let mut header = [0u8; 4];
    read_full(reader, &mut header)?;
    let length = u32::from_ne_bytes(header) as usize;
    if length > MAX_INCOMING_FRAME {
        return Err(FrameError::TooLarge(length));
    }
    let mut payload = vec![0u8; length];
    read_full(reader, &mut payload)?;
    Ok(payload)
}

/// One message to the extension, flushed at once (the browser reads it as soon as it is whole).
pub fn write_frame<W: Write>(writer: &mut W, payload: &[u8]) -> io::Result<()> {
    if payload.len() > MAX_OUTGOING_FRAME {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "native message above 1 MB",
        ));
    }
    let length = u32::try_from(payload.len())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "length"))?;
    writer.write_all(&length.to_ne_bytes())?;
    writer.write_all(payload)?;
    writer.flush()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip_uses_native_byte_order() {
        let mut out = Vec::new();
        write_frame(&mut out, br#"{"type":"ping"}"#).unwrap();
        assert_eq!(&out[..4], &(15u32).to_ne_bytes());
        let back = read_frame(&mut &out[..]).unwrap();
        assert_eq!(back, br#"{"type":"ping"}"#);
    }

    #[test]
    fn empty_input_is_the_end_not_an_error() {
        assert!(matches!(read_frame(&mut &b""[..]), Err(FrameError::Eof)));
        // A header cut short or a body cut short is also the pipe closing.
        assert!(matches!(
            read_frame(&mut &b"\x05\x00"[..]),
            Err(FrameError::Eof)
        ));
        let mut cut = (10u32).to_ne_bytes().to_vec();
        cut.extend_from_slice(b"{}");
        assert!(matches!(read_frame(&mut &cut[..]), Err(FrameError::Eof)));
    }

    #[test]
    fn oversized_requests_are_refused_before_reading_them() {
        let header = ((MAX_INCOMING_FRAME + 1) as u32).to_ne_bytes();
        assert!(matches!(
            read_frame(&mut &header[..]),
            Err(FrameError::TooLarge(_))
        ));
        let mut sink = Vec::new();
        assert!(write_frame(&mut sink, &vec![b' '; MAX_OUTGOING_FRAME + 1]).is_err());
        assert!(sink.is_empty());
    }
}

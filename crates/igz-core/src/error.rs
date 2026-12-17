use std::fmt;

#[derive(Debug)]
pub enum Error {
    /// The bytes are not a valid `.igz` or `.igzpack` file.
    Format(String),
    /// The track cannot be encoded (no usable fix, value out of the range of the format).
    Encode(String),
    Io(std::io::Error),
}

pub type Result<T> = std::result::Result<T, Error>;

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Format(s) | Error::Encode(s) => f.write_str(s),
            Error::Io(e) => e.fmt(f),
        }
    }
}

impl std::error::Error for Error {}

impl From<std::io::Error> for Error {
    fn from(e: std::io::Error) -> Self {
        Error::Io(e)
    }
}

pub(crate) fn format_err<T>(msg: impl Into<String>) -> Result<T> {
    Err(Error::Format(msg.into()))
}

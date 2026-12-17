//! `.vltpack` corpus archive (FORMAT § 7).

use crate::codec::{decode_flight, Reader, Writer};
use crate::error::{format_err, Error, Result};
use crate::geo::to_igc_units;
use crate::model::{Flight, Piece, Timeline};
use crate::reconstruct::projection;

pub const MAGIC: &[u8; 4] = b"IGZP";
pub const VERSION: u8 = 1;
/// Index offset (u64), number of flights (u32), CRC-32 of the index (u32), little endian.
const FOOTER: usize = 16;

pub const DEFAULT_DICT_SIZE: usize = 16384;
pub const DEFAULT_LEVEL: i32 = 19;

/// Index entry of one flight.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Entry {
    pub name: String,
    pub offset: u64,
    pub size: u64,
    pub raw_size: u64,
    /// Days since 2000-01-01.
    pub date: i64,
    pub t0: i64,
    pub duration: i64,
    /// Origin, 1/60000 degree.
    pub lat0: i64,
    pub lon0: i64,
    /// `lat_min, lat_max, lon_min, lon_max`, 1/60000 degree.
    pub bbox: [i64; 4],
    pub src_hash: [u8; 8],
}

impl Entry {
    fn write(&self, w: &mut Writer) {
        w.uv(self.name.len() as u64);
        w.raw(self.name.as_bytes());
        for v in [self.offset, self.size, self.raw_size, self.date as u64, self.t0 as u64, self.duration as u64] {
            w.uv(v);
        }
        for v in [self.lat0, self.lon0, self.bbox[0], self.bbox[1], self.bbox[2], self.bbox[3]] {
            w.sv(v);
        }
        w.raw(&self.src_hash);
    }

    fn read(r: &mut Reader) -> Result<Entry> {
        let n = r.uv()? as usize;
        let name =
            String::from_utf8(r.take(n)?.to_vec()).map_err(|_| Error::Format("flight name is not UTF-8".into()))?;
        let (offset, size, raw_size) = (r.uv()?, r.uv()?, r.uv()?);
        let (date, t0, duration) = (r.uvi()?, r.uvi()?, r.uvi()?);
        let (lat0, lon0) = (r.sv()?, r.sv()?);
        let bbox = [r.sv()?, r.sv()?, r.sv()?, r.sv()?];
        let mut src_hash = [0u8; 8];
        src_hash.copy_from_slice(r.take(8)?);
        Ok(Entry { name, offset, size, raw_size, date, t0, duration, lat0, lon0, bbox, src_hash })
    }

    /// Entry of a flight stored as `size` compressed bytes at `offset`.
    fn of(name: &str, blob: &[u8], f: &Flight, offset: u64, size: u64) -> Entry {
        let tl = Timeline::new(f);
        let mut pts: Vec<[f64; 2]> = vec![[0.0, 0.0]];
        let xy = |p: &[i64; 3]| [p[0] as f64, p[1] as f64];
        for p in &tl.pieces {
            match p {
                Piece::Segment { a, b, .. } => pts.extend([xy(a), xy(b)]),
                Piece::Ground { p, .. } => pts.push(xy(p)),
                Piece::Gap { end, .. } => pts.push(xy(end)),
                Piece::Raw { xyz, .. } => pts.extend(xyz.iter().map(|v| [v[0], v[1]])),
                Piece::Spiral(s) => {
                    let r = s.legs.iter().map(|g| g.dev_mean).max().unwrap_or(0) as f64;
                    for k in &s.knots {
                        pts.extend([[k[0] - r, k[1] - r], [k[0] + r, k[1] + r]]);
                    }
                }
            }
        }
        let proj = projection(f);
        let mut bb = [f64::INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::NEG_INFINITY];
        for p in pts {
            let (lat, lon) = proj.inverse(p[0], p[1]);
            bb = [bb[0].min(lat), bb[1].max(lat), bb[2].min(lon), bb[3].max(lon)];
        }
        Entry {
            name: name.to_string(),
            offset,
            size,
            raw_size: blob.len() as u64,
            date: f.date.days_since_2000(),
            t0: f.t0,
            duration: tl.t_end,
            lat0: f.lat0,
            lon0: f.lon0,
            bbox: bb.map(to_igc_units),
            src_hash: f.src_hash,
        }
    }
}

/// An archive loaded in memory.
pub struct PackReader {
    data: Vec<u8>,
    pub dictionary: Vec<u8>,
    pub entries: Vec<Entry>,
    index_offset: usize,
}

impl PackReader {
    pub fn new(data: Vec<u8>) -> Result<PackReader> {
        if data.len() < 5 + FOOTER || &data[..4] != MAGIC {
            return format_err("not a Volight archive (bad magic)");
        }
        let (dictionary, index, count) = {
            let mut r = Reader::new(&data);
            r.pos = 4;
            if r.u8()? != VERSION {
                return format_err("unsupported archive version");
            }
            let n = r.uv()? as usize;
            let dictionary = r.take(n)?.to_vec();
            let foot = &data[data.len() - FOOTER..];
            let idx_off = u64::from_le_bytes(foot[..8].try_into().unwrap());
            let count = u32::from_le_bytes(foot[8..12].try_into().unwrap());
            let crc = u32::from_le_bytes(foot[12..].try_into().unwrap());
            let idx_off = usize::try_from(idx_off).ok().filter(|&o| o >= r.pos && o <= data.len() - FOOTER);
            let Some(idx_off) = idx_off else { return format_err("archive index out of the file") };
            if crc32fast::hash(&data[idx_off..data.len() - FOOTER]) != crc {
                return format_err("archive index CRC mismatch");
            }
            (dictionary, idx_off, count)
        };
        let mut r = Reader::new(&data[index..data.len() - FOOTER]);
        let entries = (0..count).map(|_| Entry::read(&mut r)).collect::<Result<Vec<_>>>()?;
        Ok(PackReader { data, dictionary, entries, index_offset: index })
    }

    pub fn open(path: impl AsRef<std::path::Path>) -> Result<PackReader> {
        PackReader::new(std::fs::read(path)?)
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// `.vlt` bytes of flight `i`.
    pub fn blob(&self, i: usize) -> Result<Vec<u8>> {
        let e = &self.entries[i];
        let end = e.offset.checked_add(e.size).filter(|&end| end <= self.index_offset as u64);
        let Some(end) = end else { return format_err("flight out of the archive") };
        let comp = &self.data[e.offset as usize..end as usize];
        let mut d = zstd::bulk::Decompressor::with_dictionary(&self.dictionary)?;
        d.decompress(comp, e.raw_size.min(1 << 30) as usize).map_err(|e| Error::Format(format!("zstd: {e}")))
    }

    pub fn flight(&self, i: usize) -> Result<Flight> {
        decode_flight(&self.blob(i)?)
    }

    pub fn find(&self, name: &str) -> Option<usize> {
        self.entries.iter().position(|e| e.name == name)
    }
}

fn train(blobs: &[&[u8]], size: usize) -> Vec<u8> {
    if size == 0 || blobs.len() < 8 {
        return Vec::new();
    }
    zstd::dict::from_samples(blobs, size).unwrap_or_default()
}

fn append_blobs(
    w: &mut Writer,
    entries: &mut Vec<Entry>,
    items: &[(String, Vec<u8>)],
    dictionary: &[u8],
    level: i32,
) -> Result<()> {
    let mut c = zstd::bulk::Compressor::with_dictionary(level, dictionary)?;
    for (name, blob) in items {
        let f = decode_flight(blob)?; // validate
        let comp = c.compress(blob)?;
        entries.push(Entry::of(name, blob, &f, w.buf.len() as u64, comp.len() as u64));
        w.raw(&comp);
    }
    Ok(())
}

fn finish(mut w: Writer, entries: &[Entry]) -> Vec<u8> {
    let mut iw = Writer::default();
    for e in entries {
        e.write(&mut iw);
    }
    let off = w.buf.len() as u64;
    w.raw(&iw.buf);
    w.raw(&off.to_le_bytes());
    w.raw(&(entries.len() as u32).to_le_bytes());
    w.raw(&crc32fast::hash(&iw.buf).to_le_bytes());
    w.buf
}

/// Bytes of a new archive made of `(name, vlt bytes)` items.
pub fn write_pack(items: &[(String, Vec<u8>)], dict_size: usize, level: i32) -> Result<Vec<u8>> {
    let blobs: Vec<&[u8]> = items.iter().map(|(_, b)| b.as_slice()).collect();
    let dictionary = train(&blobs, dict_size);
    let mut w = Writer::default();
    w.raw(MAGIC);
    w.u8(VERSION);
    w.uv(dictionary.len() as u64);
    w.raw(&dictionary);
    let mut entries = Vec::with_capacity(items.len());
    append_blobs(&mut w, &mut entries, items, &dictionary, level)?;
    Ok(finish(w, &entries))
}

/// Bytes of an existing archive with flights added: blobs are appended with the dictionary of the
/// archive, the index and the footer are rewritten.
pub fn append_pack(pack: PackReader, items: &[(String, Vec<u8>)], level: i32) -> Result<Vec<u8>> {
    let PackReader { mut data, dictionary, mut entries, index_offset } = pack;
    data.truncate(index_offset);
    let mut w = Writer { buf: data };
    append_blobs(&mut w, &mut entries, items, &dictionary, level)?;
    Ok(finish(w, &entries))
}

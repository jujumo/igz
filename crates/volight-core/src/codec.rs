//! `.vlt` binary serialisation (FORMAT § 6).

use crate::date::Date;
use crate::error::{format_err, Error, Result};
use crate::igc::Meta;
use crate::model::{Element, Flight, Leg, RawFixes, GAP, GROUND, PATH, RAW};

pub const MAGIC: &[u8; 4] = b"IGZF";
pub const VERSION: u8 = 1;

const F_ALT_BARO: u8 = 1;
const F_ALT2: u8 = 2;
const F_TRIMMED: u8 = 4;
const F_META: u8 = 8;

// ------------------------------------------------------------------------------------- varints

fn zigzag(v: i64) -> u64 {
    ((v << 1) ^ (v >> 63)) as u64
}

fn unzigzag(u: u64) -> i64 {
    (u >> 1) as i64 ^ -((u & 1) as i64)
}

#[derive(Default)]
pub struct Writer {
    pub buf: Vec<u8>,
}

impl Writer {
    /// Unsigned LEB128 varint.
    pub fn uv(&mut self, mut v: u64) {
        loop {
            let b = (v & 0x7F) as u8;
            v >>= 7;
            if v != 0 {
                self.buf.push(b | 0x80);
            } else {
                self.buf.push(b);
                return;
            }
        }
    }

    /// Unsigned varint of a value that must not be negative.
    pub fn uv_checked(&mut self, v: i64, what: &str) -> Result<()> {
        let v = u64::try_from(v).map_err(|_| Error::Encode(format!("negative value for {what}: {v}")))?;
        self.uv(v);
        Ok(())
    }

    /// Signed (zigzag) varint.
    pub fn sv(&mut self, v: i64) {
        self.uv(zigzag(v));
    }

    pub fn u8(&mut self, v: u8) {
        self.buf.push(v);
    }

    pub fn raw(&mut self, b: &[u8]) {
        self.buf.extend_from_slice(b);
    }
}

pub struct Reader<'a> {
    data: &'a [u8],
    pub pos: usize,
}

impl<'a> Reader<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Reader { data, pos: 0 }
    }

    pub fn is_at_end(&self) -> bool {
        self.pos == self.data.len()
    }

    pub fn u8(&mut self) -> Result<u8> {
        let b = *self.data.get(self.pos).ok_or_else(|| Error::Format("truncated file".into()))?;
        self.pos += 1;
        Ok(b)
    }

    pub fn uv(&mut self) -> Result<u64> {
        let mut v = 0u64;
        let mut shift = 0;
        loop {
            let b = self.u8()?;
            if shift >= 63 && (b & 0x7F) > 1 {
                return format_err("varint too long");
            }
            v |= ((b & 0x7F) as u64) << shift;
            if b & 0x80 == 0 {
                return Ok(v);
            }
            shift += 7;
            if shift > 63 {
                return format_err("varint too long");
            }
        }
    }

    /// Unsigned varint that must fit a signed 64-bit value.
    pub fn uvi(&mut self) -> Result<i64> {
        i64::try_from(self.uv()?).map_err(|_| Error::Format("value out of range".into()))
    }

    pub fn sv(&mut self) -> Result<i64> {
        Ok(unzigzag(self.uv()?))
    }

    pub fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        let end = self.pos.checked_add(n).filter(|&e| e <= self.data.len());
        let Some(end) = end else { return format_err("truncated file") };
        let b = &self.data[self.pos..end];
        self.pos = end;
        Ok(b)
    }
}

// ------------------------------------------------------------------------------------- elements

fn write_leg(w: &mut Writer, g: &Leg) -> Result<()> {
    w.uv_checked(g.dt, "leg duration")?;
    w.sv(g.dx);
    w.sv(g.dy);
    if g.dt == 0 {
        return Ok(());
    }
    w.sv(g.dz);
    w.sv(g.turns);
    w.raw(&[g.v_min, g.v_max, g.vz_min as u8, g.vz_max as u8, g.dev_mean, g.dev_std]);
    Ok(())
}

fn read_leg(r: &mut Reader) -> Result<Leg> {
    let dt = r.uvi()?;
    let (dx, dy) = (r.sv()?, r.sv()?);
    if dt == 0 {
        return Ok(Leg::link(dx, dy));
    }
    let (dz, turns) = (r.sv()?, r.sv()?);
    let b = r.take(6)?;
    Ok(Leg {
        dt,
        dx,
        dy,
        dz,
        turns,
        v_min: b[0],
        v_max: b[1],
        vz_min: b[2] as i8,
        vz_max: b[3] as i8,
        dev_mean: b[4],
        dev_std: b[5],
    })
}

/// Size of a leg in the file, bytes.
pub fn leg_size(g: &Leg) -> usize {
    let mut w = Writer::default();
    let _ = write_leg(&mut w, g);
    w.buf.len()
}

/// Bytes of the `.vlt` file of a flight.
pub fn encode_flight(f: &Flight) -> Result<Vec<u8>> {
    let mut w = Writer::default();
    w.raw(MAGIC);
    w.u8(VERSION);
    let meta: Vec<(u8, &str)> = f.meta.fields().filter(|(_, _, v)| !v.is_empty()).map(|(tag, _, v)| (tag, v)).collect();
    let flags = (if f.alt_baro_ref { F_ALT_BARO } else { 0 })
        | (if f.alt2.is_some() { F_ALT2 } else { 0 })
        | (if f.trimmed { F_TRIMMED } else { 0 })
        | (if meta.is_empty() { 0 } else { F_META });
    w.u8(flags);
    w.uv_checked(f.date.days_since_2000(), "date (before 2000-01-01)")?;
    w.uv_checked(f.t0, "start time")?;
    w.sv(f.lat0);
    w.sv(f.lon0);
    w.sv(f.z0);
    w.uv_checked(f.period, "period")?;
    w.uv_checked(f.eps_xt, "tolerance")?;
    w.uv_checked(f.eps_at, "tolerance")?;
    w.uv_checked(f.eps_v, "tolerance")?;
    if let Some((off, drift)) = f.alt2 {
        w.sv(off);
        w.sv(drift);
    }
    w.raw(&f.src_hash);
    if !meta.is_empty() {
        w.uv(meta.len() as u64);
        for (tag, v) in meta {
            w.u8(tag);
            w.uv(v.len() as u64);
            w.raw(v.as_bytes());
        }
    }
    w.uv(f.elements.len() as u64);
    let (mut st, mut sx, mut sy, mut sz) = (0i64, 0i64, 0i64, f.z0);
    for el in &f.elements {
        match el {
            Element::Path(legs) => {
                w.u8(PATH);
                w.uv(legs.len() as u64);
                for g in legs {
                    write_leg(&mut w, g)?;
                    (st, sx, sy, sz) = (st + g.dt, sx + g.dx, sy + g.dy, sz + g.dz);
                }
            }
            Element::Raw(r) => {
                w.u8(RAW);
                w.uv(r.t.len() as u64);
                let (mut dx0, mut dy0, mut dz0) = (0, 0, 0);
                for i in 0..r.t.len() {
                    let (dx, dy, dz) = (r.x[i] - sx, r.y[i] - sy, r.z[i] - sz);
                    w.uv_checked(r.t[i] - st, "time step")?;
                    w.sv(dx - dx0);
                    w.sv(dy - dy0);
                    w.sv(dz - dz0);
                    (dx0, dy0, dz0) = (dx, dy, dz);
                    (st, sx, sy, sz) = (r.t[i], r.x[i], r.y[i], r.z[i]);
                }
            }
            Element::Gap { dt, dx, dy, dz } => {
                w.u8(GAP);
                w.uv_checked(*dt, "gap duration")?;
                w.sv(*dx);
                w.sv(*dy);
                w.sv(*dz);
                (st, sx, sy, sz) = (st + dt, sx + dx, sy + dy, sz + dz);
            }
            Element::Ground { dt } => {
                w.u8(GROUND);
                w.uv_checked(*dt, "ground duration")?;
                st += dt;
            }
        }
    }
    let crc = crc32fast::hash(&w.buf);
    w.raw(&crc.to_le_bytes());
    Ok(w.buf)
}

/// Read the bytes of a `.vlt` file.
pub fn decode_flight(data: &[u8]) -> Result<Flight> {
    if data.len() < 4 + 1 + 1 + 4 {
        return format_err("file too short");
    }
    if &data[..4] != MAGIC {
        return format_err("not a Volight file (bad magic)");
    }
    let (body, crc) = data.split_at(data.len() - 4);
    if crc32fast::hash(body).to_le_bytes() != crc {
        return format_err("CRC mismatch");
    }
    let mut r = Reader::new(body);
    r.pos = 4;
    let version = r.u8()?;
    if version != VERSION {
        return format_err(format!("unsupported version {version}"));
    }
    let flags = r.u8()?;
    if flags & !0x0F != 0 {
        return format_err(format!("unknown flags {flags:#x}"));
    }
    let days = r.uvi()?;
    if days > 3_000_000 {
        return format_err("date out of range");
    }
    let date = Date::from_days_since_2000(days);
    let t0 = r.uvi()?;
    let (lat0, lon0, z0) = (r.sv()?, r.sv()?, r.sv()?);
    let period = r.uvi()?;
    let (eps_xt, eps_at, eps_v) = (r.uvi()?, r.uvi()?, r.uvi()?);
    let alt2 = if flags & F_ALT2 != 0 { Some((r.sv()?, r.sv()?)) } else { None };
    let mut src_hash = [0u8; 8];
    src_hash.copy_from_slice(r.take(8)?);
    let mut meta = Meta::default();
    if flags & F_META != 0 {
        for _ in 0..r.uv()? {
            let tag = r.u8()?;
            let n = r.uv()? as usize;
            let v = String::from_utf8_lossy(r.take(n)?).into_owned();
            if let Some(slot) = meta.slot(tag) {
                *slot = Some(v);
            }
        }
    }
    let n_el = r.uv()?;
    let mut elements = Vec::new();
    let (mut st, mut sx, mut sy, mut sz) = (0i64, 0i64, 0i64, z0);
    let add = |a: i64, b: i64| a.checked_add(b).ok_or_else(|| Error::Format("value out of range".into()));
    for _ in 0..n_el {
        let b = r.u8()?;
        if b & !0x07 != 0 {
            return format_err(format!("reserved bits set in element byte {b:#x}"));
        }
        match b & 0x07 {
            PATH => {
                let n = r.uv()?;
                let mut legs = Vec::new();
                for _ in 0..n {
                    let g = read_leg(&mut r)?;
                    (st, sx, sy, sz) = (add(st, g.dt)?, add(sx, g.dx)?, add(sy, g.dy)?, add(sz, g.dz)?);
                    legs.push(g);
                }
                elements.push(Element::Path(legs));
            }
            RAW => {
                let n = r.uv()?;
                let mut raw = RawFixes::default();
                let (mut dx0, mut dy0, mut dz0) = (0i64, 0i64, 0i64);
                for _ in 0..n {
                    let dt = r.uvi()?;
                    let (dx, dy, dz) = (add(dx0, r.sv()?)?, add(dy0, r.sv()?)?, add(dz0, r.sv()?)?);
                    (st, sx, sy, sz) = (add(st, dt)?, add(sx, dx)?, add(sy, dy)?, add(sz, dz)?);
                    raw.t.push(st);
                    raw.x.push(sx);
                    raw.y.push(sy);
                    raw.z.push(sz);
                    (dx0, dy0, dz0) = (dx, dy, dz);
                }
                elements.push(Element::Raw(raw));
            }
            GAP => {
                let (dt, dx, dy, dz) = (r.uvi()?, r.sv()?, r.sv()?, r.sv()?);
                (st, sx, sy, sz) = (add(st, dt)?, add(sx, dx)?, add(sy, dy)?, add(sz, dz)?);
                elements.push(Element::Gap { dt, dx, dy, dz });
            }
            GROUND => {
                let dt = r.uvi()?;
                st = add(st, dt)?;
                elements.push(Element::Ground { dt });
            }
            kind => return format_err(format!("unknown element type {kind}")),
        }
    }
    if !r.is_at_end() {
        return format_err("trailing bytes before CRC");
    }
    Ok(Flight {
        date,
        t0,
        lat0,
        lon0,
        z0,
        period,
        eps_xt,
        eps_at,
        eps_v,
        alt_baro_ref: flags & F_ALT_BARO != 0,
        alt2,
        trimmed: flags & F_TRIMMED != 0,
        src_hash,
        meta,
        elements,
        version,
    })
}

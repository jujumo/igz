//! `volight`: command-line tool for the Volight format.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Instant;

use anyhow::{anyhow, bail, Context, Result};
use clap::{Args, Parser, Subcommand};
use rayon::prelude::*;

use volight_core::codec::leg_size;
use volight_core::date::Date;
use volight_core::model::{Element, Timeline};
use volight_core::pack::{append_pack, write_pack, PackReader, DEFAULT_DICT_SIZE, DEFAULT_LEVEL};
use volight_core::query::{closest_approach, Verdict};
use volight_core::{check_guarantees, decode_flight, encode_flight, encode_track, parse_igc, to_igc, Params};

#[derive(Parser)]
#[command(name = "volight", version, about = "Volight: compact, lossy paragliding tracks.")]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// IGC -> Volight, file by file
    Encode(Encode),
    /// Volight -> plausible IGC track
    Decode(Decode),
    /// IGC -> Volight for whole directories, in parallel
    Convert(Convert),
    /// Header, statistics and legs of a Volight file
    Inspect(Inspect),
    /// Build a .vltpack archive from .vlt (or .igc) files
    Pack(Pack),
    /// Extract .vlt files from an archive
    Unpack(Unpack),
    /// List the flights of an archive
    Ls { archive: PathBuf },
    /// Flights passing within a radius of a point
    Near(Near),
}

#[derive(Args, Clone)]
struct Tolerances {
    /// Cross-track tolerance, m
    #[arg(long, default_value_t = 25, value_parser = clap::value_parser!(i64).range(1..))]
    eps_xt: i64,
    /// Along-track tolerance, m
    #[arg(long, default_value_t = 50, value_parser = clap::value_parser!(i64).range(1..))]
    eps_at: i64,
    /// Altitude tolerance, m
    #[arg(long, default_value_t = 10, value_parser = clap::value_parser!(i64).range(1..))]
    eps_v: i64,
}

#[derive(Args, Clone)]
struct EncodeOpts {
    #[command(flatten)]
    tol: Tolerances,
    /// Omit the pilot name
    #[arg(long)]
    no_pilot: bool,
    /// Do not trim ground time
    #[arg(long)]
    keep_ground: bool,
    /// Check the guarantees after encoding
    #[arg(long)]
    check: bool,
}

impl EncodeOpts {
    fn params(&self) -> Params {
        Params { anonymise: self.no_pilot, trim: !self.keep_ground, ..self.tol.params() }
    }
}

impl Tolerances {
    fn params(&self) -> Params {
        Params { eps_xt: self.eps_xt, eps_at: self.eps_at, eps_v: self.eps_v, ..Params::default() }
    }
}

#[derive(Args)]
struct Encode {
    #[arg(required = true)]
    inputs: Vec<PathBuf>,
    /// Output file (single input)
    #[arg(short, long)]
    output: Option<PathBuf>,
    /// Output directory
    #[arg(short = 'd', long)]
    out_dir: Option<PathBuf>,
    #[command(flatten)]
    opts: EncodeOpts,
}

#[derive(Args)]
struct Decode {
    #[arg(required = true)]
    inputs: Vec<PathBuf>,
    #[arg(short, long)]
    output: Option<PathBuf>,
    #[arg(short = 'd', long)]
    out_dir: Option<PathBuf>,
    /// Sampling period, s (default: the source's)
    #[arg(long, value_parser = clap::value_parser!(i64).range(1..))]
    period: Option<i64>,
}

#[derive(Args)]
struct Convert {
    /// IGC files, or directories searched recursively for .igc files
    #[arg(required = true)]
    inputs: Vec<PathBuf>,
    /// Output directory: one .vlt per flight, same sub-directories as the input
    #[arg(short = 'd', long, required_unless_present = "output", conflicts_with = "output")]
    out_dir: Option<PathBuf>,
    /// Output archive (.vltpack) holding every flight
    #[arg(short, long)]
    output: Option<PathBuf>,
    /// Number of threads (default: all cores)
    #[arg(short, long)]
    jobs: Option<usize>,
    /// Convert again the flights whose .vlt file already exists
    #[arg(long)]
    force: bool,
    /// zstd dictionary size of the archive, 0 = none
    #[arg(long, default_value_t = DEFAULT_DICT_SIZE)]
    dict_size: usize,
    #[command(flatten)]
    opts: EncodeOpts,
}

#[derive(Args)]
struct Inspect {
    vlt: PathBuf,
    /// List the legs
    #[arg(long)]
    legs: bool,
}

#[derive(Args)]
struct Pack {
    #[arg(required = true)]
    inputs: Vec<PathBuf>,
    #[arg(short, long)]
    output: PathBuf,
    /// Add to an existing archive
    #[arg(long)]
    append: bool,
    /// zstd dictionary size, 0 = none
    #[arg(long, default_value_t = DEFAULT_DICT_SIZE)]
    dict_size: usize,
    #[command(flatten)]
    tol: Tolerances,
}

#[derive(Args)]
struct Unpack {
    archive: PathBuf,
    #[arg(short = 'd', long, default_value = ".")]
    out_dir: PathBuf,
    /// Only these flights
    #[arg(long, num_args = 0..)]
    name: Vec<String>,
}

#[derive(Args)]
struct Near {
    /// .vlt or .vltpack files
    #[arg(required = true)]
    inputs: Vec<PathBuf>,
    #[arg(long, allow_negative_numbers = true)]
    lat: f64,
    #[arg(long, allow_negative_numbers = true)]
    lon: f64,
    /// Radius, m
    #[arg(long, default_value_t = 1000.0)]
    radius: f64,
    /// Also list flights that do not pass
    #[arg(long)]
    all: bool,
}

fn read(path: &Path) -> Result<Vec<u8>> {
    std::fs::read(path).with_context(|| format!("cannot read {}", path.display()))
}

fn write(path: &Path, data: &[u8]) -> Result<()> {
    if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty()) {
        std::fs::create_dir_all(dir).with_context(|| format!("cannot create {}", dir.display()))?;
    }
    std::fs::write(path, data).with_context(|| format!("cannot write {}", path.display()))
}

fn has_ext(path: &Path, ext: &str) -> bool {
    path.extension().is_some_and(|e| e.eq_ignore_ascii_case(ext))
}

fn stem(path: &Path) -> String {
    path.file_stem().unwrap_or_default().to_string_lossy().into_owned()
}

/// Output path of `inp`: `-o` for a single input, else the input name with the new extension, in
/// `-d` or next to the input.
fn out_path(inp: &Path, output: &Option<PathBuf>, out_dir: &Option<PathBuf>, ext: &str, many: bool) -> PathBuf {
    match (output, many) {
        (Some(o), false) => o.clone(),
        _ => out_dir.as_deref().or(inp.parent()).unwrap_or(Path::new("")).join(format!("{}.{ext}", stem(inp))),
    }
}

/// IGC bytes to Volight bytes; with `check`, also the violations of the guarantees.
fn encode_bytes(igc: &[u8], par: &Params, check: bool) -> Result<(Vec<u8>, Vec<String>)> {
    let (flight, prep) = encode_track(&parse_igc(igc), par)?;
    let violations = if check { check_guarantees(&flight, &prep, 1e-6) } else { Vec::new() };
    Ok((encode_flight(&flight)?, violations))
}

// ------------------------------------------------------------------------------------- commands

fn cmd_encode(a: Encode) -> Result<()> {
    let par = a.opts.params();
    let many = a.inputs.len() > 1;
    for inp in &a.inputs {
        let start = Instant::now();
        let igc = read(inp)?;
        let (data, violations) = encode_bytes(&igc, &par, a.opts.check).with_context(|| inp.display().to_string())?;
        let out = out_path(inp, &a.output, &a.out_dir, "vlt", many);
        write(&out, &data)?;
        let mut msg = format!(
            "{}: {} -> {} bytes (x{:.0})",
            inp.display(),
            igc.len(),
            data.len(),
            igc.len() as f64 / data.len() as f64
        );
        if a.opts.check {
            msg += &format!(", {} violations", violations.len());
            for v in violations.iter().take(5) {
                msg += &format!("\n  {v}");
            }
        }
        println!("{msg}, {:.3} s -> {}", start.elapsed().as_secs_f64(), out.display());
    }
    Ok(())
}

fn cmd_decode(a: Decode) -> Result<()> {
    let many = a.inputs.len() > 1;
    for inp in &a.inputs {
        let flight = decode_flight(&read(inp)?).with_context(|| inp.display().to_string())?;
        let out = out_path(inp, &a.output, &a.out_dir, "igc", many);
        write(&out, to_igc(&flight, a.period).as_bytes())?;
        println!("{} -> {}", inp.display(), out.display());
    }
    Ok(())
}

/// The `.igc` files of the inputs, each with its name relative to the input it comes from.
fn find_igc(inputs: &[PathBuf]) -> Result<Vec<(PathBuf, PathBuf)>> {
    let mut out = Vec::new();
    for inp in inputs {
        if inp.is_dir() {
            for e in walkdir::WalkDir::new(inp).follow_links(true).sort_by_file_name() {
                let e = e.with_context(|| format!("cannot list {}", inp.display()))?;
                if e.file_type().is_file() && has_ext(e.path(), "igc") {
                    let rel = e.path().strip_prefix(inp).unwrap_or(e.path()).to_path_buf();
                    out.push((e.path().to_path_buf(), rel));
                }
            }
        } else if inp.is_file() {
            out.push((inp.clone(), PathBuf::from(inp.file_name().unwrap_or_default())));
        } else {
            bail!("{}: no such file or directory", inp.display());
        }
    }
    Ok(out)
}

enum Outcome {
    Done { igc: usize, vlt: usize, blob: Option<Vec<u8>> },
    Skipped,
    Failed(String),
}

fn cmd_convert(a: Convert) -> Result<()> {
    if let Some(n) = a.jobs {
        rayon::ThreadPoolBuilder::new().num_threads(n).build_global().context("cannot start the thread pool")?;
    }
    let par = a.opts.params();
    let files = find_igc(&a.inputs)?;
    let start = Instant::now();
    let done = AtomicUsize::new(0);
    let total = files.len();
    let outcomes: Vec<Outcome> = files
        .par_iter()
        .map(|(path, rel)| {
            let out = a.out_dir.as_ref().map(|d| d.join(rel).with_extension("vlt"));
            let outcome = (|| -> Result<Outcome> {
                if let Some(out) = &out {
                    if !a.force && out.exists() {
                        return Ok(Outcome::Skipped);
                    }
                }
                let igc = read(path)?;
                let (data, violations) = encode_bytes(&igc, &par, a.opts.check)?;
                if let Some(v) = violations.first() {
                    bail!("{} violations of the guarantees, first: {v}", violations.len());
                }
                let (n_igc, n_vlt) = (igc.len(), data.len());
                match &out {
                    Some(out) => {
                        write(out, &data)?;
                        Ok(Outcome::Done { igc: n_igc, vlt: n_vlt, blob: None })
                    }
                    None => Ok(Outcome::Done { igc: n_igc, vlt: n_vlt, blob: Some(data) }),
                }
            })()
            .unwrap_or_else(|e| Outcome::Failed(format!("{e:#}")));
            let n = done.fetch_add(1, Ordering::Relaxed) + 1;
            if n % 2000 == 0 {
                eprintln!("{n} / {total} flights, {:.0} s", start.elapsed().as_secs_f64());
            }
            outcome
        })
        .collect();

    let (mut n_done, mut n_skipped, mut n_failed, mut b_igc, mut b_vlt) = (0usize, 0usize, 0usize, 0usize, 0usize);
    let mut items = Vec::new();
    for ((path, rel), outcome) in files.iter().zip(outcomes) {
        match outcome {
            Outcome::Done { igc, vlt, blob } => {
                n_done += 1;
                b_igc += igc;
                b_vlt += vlt;
                if let Some(blob) = blob {
                    // name in the archive: relative path without extension, with '/' on every platform
                    let name = rel
                        .with_extension("")
                        .components()
                        .map(|c| c.as_os_str().to_string_lossy())
                        .collect::<Vec<_>>()
                        .join("/");
                    items.push((name, blob));
                }
            }
            Outcome::Skipped => n_skipped += 1,
            Outcome::Failed(e) => {
                n_failed += 1;
                eprintln!("error: {}: {e}", path.display());
            }
        }
    }
    let mut msg = format!("{n_done} flights converted");
    if n_done > 0 {
        msg += &format!(", {b_igc} -> {b_vlt} bytes (x{:.0})", b_igc as f64 / b_vlt.max(1) as f64);
    }
    if n_skipped > 0 {
        msg += &format!(", {n_skipped} already done");
    }
    if n_failed > 0 {
        msg += &format!(", {n_failed} failed");
    }
    if let Some(output) = &a.output {
        let pack = write_pack(&items, a.dict_size, DEFAULT_LEVEL)?;
        write(output, &pack)?;
        msg += &format!(" -> {} ({} bytes)", output.display(), pack.len());
    } else if let Some(dir) = &a.out_dir {
        msg += &format!(" -> {}", dir.display());
    }
    println!("{msg}, {:.1} s", start.elapsed().as_secs_f64());
    if n_failed > 0 {
        bail!("{n_failed} of {total} flights could not be converted");
    }
    Ok(())
}

fn hms(t: i64) -> String {
    format!("{:02}:{:02}:{:02}", t / 3600, t / 60 % 60, t % 60)
}

fn cmd_inspect(a: Inspect) -> Result<()> {
    let data = read(&a.vlt)?;
    let f = decode_flight(&data)?;
    let tl = Timeline::new(&f);
    println!("Volight v{}, {} bytes", f.version, data.len());
    println!(
        "date {}  start {} UTC  duration {} s  origin {:.5}, {:.5}  z0 {} m",
        f.date,
        hms(f.t0),
        tl.t_end,
        f.lat0 as f64 / 60000.0,
        f.lon0 as f64 / 60000.0,
        f.z0
    );
    let alt2 = f.alt2.map_or("none".to_string(), |(off, drift)| format!("{off:+} m {drift:+} m/h"));
    println!(
        "tolerances xt {} m, at {} m, v {} m  period {} s  altitude {}  alt2 {alt2}  trimmed {}",
        f.eps_xt,
        f.eps_at,
        f.eps_v,
        f.period,
        if f.alt_baro_ref { "baro" } else { "GNSS" },
        f.trimmed
    );
    for (_, name, v) in f.meta.fields() {
        println!("{name}: {v}");
    }
    let s = f.stats();
    println!(
        "elements {}, segments {}, spirals {}, links {}, raw_fixes {}, gaps {}, grounds {}",
        s.elements, s.segments, s.spirals, s.links, s.raw_fixes, s.gaps, s.grounds
    );
    if a.legs {
        let mut t = 0;
        for el in &f.elements {
            match el {
                Element::Path(legs) => {
                    for g in legs {
                        let kind = if g.is_link() {
                            "link"
                        } else if g.is_spiral() {
                            "spiral"
                        } else {
                            "segment"
                        };
                        let extra = if g.is_link() {
                            String::new()
                        } else {
                            format!(
                                " dz {:+5} turns {:+6.2} v {:4.1}-{:4.1} vz {:+4.1}/{:+4.1} dev {}±{}",
                                g.dz,
                                g.turns as f64 / 4.0,
                                g.v_min as f64 / 2.0,
                                g.v_max as f64 / 2.0,
                                g.vz_min as f64 / 10.0,
                                g.vz_max as f64 / 10.0,
                                g.dev_mean,
                                g.dev_std
                            )
                        };
                        println!(
                            "{t:6} {kind:7} dt {:4} dx {:+6} dy {:+6}{extra}  [{} B]",
                            g.dt,
                            g.dx,
                            g.dy,
                            leg_size(g)
                        );
                        t += g.dt;
                    }
                }
                Element::Raw(r) => {
                    println!("{t:6} RAW     {} fixes", r.t.len());
                    t = r.t.last().copied().unwrap_or(t);
                }
                Element::Gap { dt, dx, dy, dz } => {
                    println!("{t:6} GAP     dt {dt} dx {dx:+} dy {dy:+} dz {dz:+}");
                    t += dt;
                }
                Element::Ground { dt } => {
                    println!("{t:6} GROUND  dt {dt}");
                    t += dt;
                }
            }
        }
    }
    Ok(())
}

fn cmd_pack(a: Pack) -> Result<()> {
    let par = a.tol.params();
    let items = a
        .inputs
        .par_iter()
        .map(|p| {
            let data = read(p)?;
            let blob = if has_ext(p, "igc") {
                encode_bytes(&data, &par, false).with_context(|| p.display().to_string())?.0
            } else {
                data
            };
            Ok((stem(p), blob))
        })
        .collect::<Result<Vec<_>>>()?;
    let pack = if a.append && a.output.exists() {
        append_pack(PackReader::open(&a.output)?, &items, DEFAULT_LEVEL)?
    } else {
        write_pack(&items, a.dict_size, DEFAULT_LEVEL)?
    };
    write(&a.output, &pack)?;
    let raw: usize = items.iter().map(|(_, b)| b.len()).sum();
    println!("{} flights, {raw} bytes of Volight -> {} ({} bytes)", items.len(), a.output.display(), pack.len());
    Ok(())
}

fn cmd_unpack(a: Unpack) -> Result<()> {
    let pr = PackReader::open(&a.archive)?;
    let idx: Vec<usize> = if a.name.is_empty() {
        (0..pr.len()).collect()
    } else {
        a.name
            .iter()
            .map(|n| pr.find(n).ok_or_else(|| anyhow!("no flight named {n} in the archive")))
            .collect::<Result<_>>()?
    };
    for &i in &idx {
        // names may hold sub-directories ('/'); never write outside the output directory
        let name = &pr.entries[i].name;
        let rel: PathBuf = name.split(['/', '\\']).filter(|c| !c.is_empty() && *c != "." && *c != "..").collect();
        if rel.as_os_str().is_empty() {
            bail!("flight {i} has no usable name");
        }
        let mut out = a.out_dir.join(rel).into_os_string();
        out.push(".vlt");
        write(Path::new(&out), &pr.blob(i)?)?;
    }
    println!("{} flights -> {}", idx.len(), a.out_dir.display());
    Ok(())
}

fn cmd_ls(archive: &Path) -> Result<()> {
    let pr = PackReader::open(archive)?;
    println!("{} flights, dictionary {} bytes", pr.len(), pr.dictionary.len());
    for e in &pr.entries {
        println!(
            "{:32} {} {:02}:{:02}  {:5.2} h  {:9.4} {:9.4}  {:6} B",
            e.name,
            Date::from_days_since_2000(e.date),
            e.t0 / 3600,
            e.t0 / 60 % 60,
            e.duration as f64 / 3600.0,
            e.lat0 as f64 / 60000.0,
            e.lon0 as f64 / 60000.0,
            e.size
        );
    }
    Ok(())
}

fn cmd_near(a: Near) -> Result<()> {
    let (lat_u, lon_u, r_deg) = (a.lat * 60000.0, a.lon * 60000.0, a.radius / 111000.0 * 60000.0);
    let margin_lon = r_deg / a.lat.to_radians().cos().abs().max(0.05);
    let mut rows = Vec::new();
    let mut handle = |name: String, flight: &volight_core::Flight| {
        let ap = closest_approach(flight, a.lat, a.lon);
        let verdict = ap.within(a.radius);
        if verdict != Verdict::No || a.all {
            rows.push((name, ap, verdict));
        }
    };
    for p in &a.inputs {
        if has_ext(p, "vltpack") {
            let pr = PackReader::open(p)?;
            for (i, e) in pr.entries.iter().enumerate() {
                let [la0, la1, lo0, lo1] = e.bbox.map(|v| v as f64);
                if !a.all
                    && (lat_u < la0 - r_deg
                        || lat_u > la1 + r_deg
                        || lon_u < lo0 - margin_lon
                        || lon_u > lo1 + margin_lon)
                {
                    continue;
                }
                handle(e.name.clone(), &pr.flight(i)?);
            }
        } else {
            handle(stem(p), &decode_flight(&read(p)?).with_context(|| p.display().to_string())?);
        }
    }
    rows.sort_by(|a, b| a.1.distance.total_cmp(&b.1.distance));
    for (name, ap, verdict) in rows {
        println!(
            "{name:32} {:5} {:8.0} m ± {:.0}  at t+{:.0} s ({})",
            verdict.as_str(),
            ap.distance,
            ap.margin,
            ap.t,
            ap.kind
        );
    }
    Ok(())
}

fn main() {
    let result = match Cli::parse().cmd {
        Cmd::Encode(a) => cmd_encode(a),
        Cmd::Decode(a) => cmd_decode(a),
        Cmd::Convert(a) => cmd_convert(a),
        Cmd::Inspect(a) => cmd_inspect(a),
        Cmd::Pack(a) => cmd_pack(a),
        Cmd::Unpack(a) => cmd_unpack(a),
        Cmd::Ls { archive } => cmd_ls(&archive),
        Cmd::Near(a) => cmd_near(a),
    };
    if let Err(e) = result {
        eprintln!("error: {e:#}");
        std::process::exit(1);
    }
}

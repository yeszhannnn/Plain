//! plain test --coverage: which lines and which sides of every "if" the tests reached.
//! The same as plainc/coverage.py.
use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use crate::core::{walk, St};
use crate::parser::abspath;
use crate::syntax::EngError;
use crate::Program;

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum Arm {
    Sentence,
    If,
    Otherwise,
}

/// (file, line, the sentence itself or a side of it)
pub type Point = (String, u32, Arm);

type Lines = BTreeMap<u32, BTreeMap<Arm, bool>>;

pub struct Coverage {
    destination: Option<PathBuf>,
    points: Mutex<BTreeMap<Point, bool>>, // was it reached
}

/// A file of the program itself, not of a package it uses.
fn local(path: &str) -> Option<String> {
    let path = abspath(path);
    (!Path::new(&path).components().any(|c| c.as_os_str() == "plain-packages")).then_some(path)
}

fn shown(path: &str) -> String {
    let here = std::env::current_dir().unwrap_or_default();
    Path::new(path).strip_prefix(here).map_or_else(|_| path.to_owned(), |p| p.to_string_lossy().into_owned()).replace(std::path::MAIN_SEPARATOR, "/")
}

fn is(path: &str, mocked: Option<&str>) -> bool {
    mocked.is_some_and(|name| Path::new(path).file_name().is_some_and(|f| f == name))
}

/// Take --coverage [FILE] out of the arguments.
pub fn take(args: &mut Vec<String>) -> Option<Coverage> {
    let k = args.iter().position(|a| a == "--coverage")?;
    args.remove(k);
    let named = args.get(k).is_some_and(|a| !a.starts_with('-') && !a.ends_with(".eng") && !Path::new(a).is_dir());
    let destination = named.then(|| PathBuf::from(args.remove(k)));
    Some(Coverage { destination, points: Mutex::default() })
}

impl Coverage {
    /// What could be reached in a program made from this source (and the lines the tests added to it).
    pub fn expect(&self, program: &Program, source: &str, mocked: Option<&str>) {
        let (main, last) = (abspath(&program.file), source.matches('\n').count() as u32 + 1);
        let mut points = BTreeSet::new();
        let mut note = |statements: Vec<crate::core::S>| {
            for s in statements.iter().filter(|s| s.line > 0) {
                let Some(file) = local(if s.file.is_empty() { &program.file } else { &s.file }) else { continue };
                if (file == main && s.line > last) || is(&file, mocked) { continue; }
                if matches!(s.k, St::If { .. }) && s.written {
                    points.insert((file.clone(), s.line, Arm::If));
                    points.insert((file.clone(), s.line, Arm::Otherwise));
                }
                points.insert((file, s.line, Arm::Sentence));
            }
        };
        note(walk(&program.prog));
        for sig in &program.funcs.sigs {
            note(walk(&sig.body.borrow()));
        }
        let mut known = self.points.lock().unwrap();
        for point in points {
            known.entry(point).or_insert(false);
        }
    }

    /// The numbers a program left in its log are places in the list of points its build gave.
    pub fn read(&self, points: &[Point], log: &Path, mocked: Option<&str>) {
        let Ok(rows) = std::fs::read_to_string(log) else { return }; // it stopped before its first sentence
        let mut known = self.points.lock().unwrap();
        for (file, line, arm) in rows.split_inclusive('\n').filter_map(|row| points.get(row.strip_suffix('\n')?.parse::<usize>().ok()?)) {
            if is(file, mocked) { continue; }
            if let Some(reached) = known.get_mut(&(abspath(file), *line, *arm)) { *reached = true; }
        }
    }

    pub fn report(&self) -> Result<(), EngError> {
        let mut files: BTreeMap<String, Lines> = BTreeMap::new();
        for ((file, line, arm), reached) in self.points.lock().unwrap().iter() {
            files.entry(shown(file)).or_default().entry(*line).or_default().insert(*arm, *reached);
        }
        let (mut lines, mut ran, mut sides, mut taken) = (0, 0, 0, 0);
        for (arm, reached) in files.values().flat_map(|rows| rows.values()).flatten() {
            if *arm == Arm::Sentence { lines += 1; ran += u32::from(*reached); } else { sides += 1; taken += u32::from(*reached); }
        }
        println!("Coverage: {ran} of {lines} lines, {taken} of {sides} branches.");
        for (name, rows) in &files {
            let mut missed: Option<(u32, u32)> = None; // lines in a row that never ran are one entry
            for (line, row) in rows {
                if !row[&Arm::Sentence] {
                    missed = Some((missed.map_or(*line, |m| m.0), *line));
                    continue;
                }
                never(name, missed.take());
                for (arm, what) in [(Arm::If, "true"), (Arm::Otherwise, "false")] {
                    if row.get(&arm) == Some(&false) {
                        println!("  {name}:{line} the \"if\" was never {what}.");
                    }
                }
            }
            never(name, missed);
        }
        if let Some(path) = &self.destination {
            std::fs::write(path, lcov(&files))
                .map_err(|_| EngError::new(format!("I couldn't write the coverage to {}.", path.display()), 0, ""))?;
        }
        Ok(())
    }
}

fn never(name: &str, missed: Option<(u32, u32)>) {
    match missed {
        Some((first, last)) if first != last => println!("  {name}:{first}-{last} never ran."),
        Some((first, _)) => println!("  {name}:{first} never ran."),
        None => {}
    }
}

/// The format editors and CI services read.
fn lcov(files: &BTreeMap<String, Lines>) -> String {
    let mut out = String::new();
    for (name, rows) in files {
        let _ = writeln!(out, "TN:\nSF:{name}");
        let (mut sides, mut taken, mut ran) = (0, 0, 0);
        for (line, row) in rows {
            for (k, arm) in [Arm::If, Arm::Otherwise].iter().enumerate() {
                let Some(reached) = row.get(arm) else { continue };
                sides += 1;
                taken += u32::from(*reached);
                let count = if row[&Arm::Sentence] { u32::from(*reached).to_string() } else { "-".to_owned() };
                let _ = writeln!(out, "BRDA:{line},0,{k},{count}");
            }
        }
        let _ = writeln!(out, "BRF:{sides}\nBRH:{taken}");
        for (line, row) in rows {
            ran += u32::from(row[&Arm::Sentence]);
            let _ = writeln!(out, "DA:{line},{}", u32::from(row[&Arm::Sentence]));
        }
        let _ = writeln!(out, "LF:{}\nLH:{ran}\nend_of_record", rows.len());
    }
    out
}

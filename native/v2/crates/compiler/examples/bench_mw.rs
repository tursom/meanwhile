//! In-process editor workloads. Pass a closed set of .mw files as arguments.
use meanwhile_blueprint::mw::{parse, syntax_diagnostics};
use meanwhile_compiler::compile_mw;
use std::{env, fs, hint::black_box, time::Instant};

fn measure<T>(name: &str, mut f: impl FnMut() -> T) {
    black_box(f());
    let mut samples = Vec::new();
    for _ in 0..31 {
        let start = Instant::now();
        black_box(f());
        samples.push(start.elapsed());
    }
    samples.sort_unstable();
    println!("{name}: median {:?}, p95 {:?}", samples[15], samples[29]);
}

fn main() {
    let sources: Vec<_> = env::args_os()
        .skip(1)
        .map(|p| fs::read_to_string(p).unwrap())
        .collect();
    assert!(!sources.is_empty(), "pass one or more MW files");
    println!(
        "{} files, {} bytes; excludes disk and process startup",
        sources.len(),
        sources.iter().map(String::len).sum::<usize>()
    );
    let parse_all = || {
        sources
            .iter()
            .map(|s| parse(s).unwrap())
            .collect::<Vec<_>>()
    };
    measure("syntax", || {
        for source in &sources {
            assert!(syntax_diagnostics(black_box(source)).is_empty());
        }
    });
    measure("parse + lower", parse_all);
    measure("parse + lower + compile", || {
        compile_mw(&parse_all()).unwrap()
    });
}

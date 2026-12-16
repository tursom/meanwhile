//! Offline trusted utility, not a public game protocol.
use meanwhile_native::{Command, Engine, WorldStore};
use std::{
    env,
    fs::File,
    io::{self, BufReader, Read},
    path::PathBuf,
};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = env::args_os().skip(1);
    let usage="world-store import NEW_DB EXPORT.jsonl | world-store create NEW_DB < start.json | world-store run DB < command.json";
    let mode = args.next().ok_or(usage)?;
    let path = PathBuf::from(args.next().ok_or(usage)?);
    let result = match mode.to_str() {
        Some("import") if args.len() == 1 => {
            let input = BufReader::new(File::open(args.next().unwrap())?);
            Engine::sqlite(path, true)?.import(input)?
        }
        Some("create" | "run") if args.len() == 0 => {
            let mut bytes = Vec::new();
            io::stdin().take((128 << 20) + 1).read_to_end(&mut bytes)?;
            if bytes.len() > 128 << 20 {
                return Err("command too large".into());
            }
            let cmd: Command = serde_json::from_slice(&bytes)?;
            let create = mode == "create";
            if create != matches!(cmd, Command::Start { .. }) {
                return Err(usage.into());
            }
            Engine::sqlite(path, create)?.execute(cmd)?
        }
        _ => return Err(usage.into()),
    };
    println!("{}", result);
    Ok(())
}

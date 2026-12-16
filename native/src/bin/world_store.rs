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
    let usage="world-store [--backend sqlite|rocksdb|blobdb|fjall|fjall-blob] (upgrade-nodes OLD_DB NEW_DB | import NEW_DB EXPORT.jsonl | create NEW_DB < start.json | run DB < command.json)";
    let mut mode = args.next().ok_or(usage)?;
    let mut backend = String::from("sqlite");
    if mode == "--backend" {
        backend = args.next().ok_or(usage)?.into_string().map_err(|_| usage)?;
        mode = args.next().ok_or(usage)?;
    }
    let path = PathBuf::from(args.next().ok_or(usage)?);
    let open = |path: &PathBuf, create| {
        if backend == "sqlite" {
            return Engine::sqlite(path, create);
        }
        #[cfg(feature = "lsm")]
        return Engine::lsm(path, create, backend.parse()?);
        #[cfg(not(feature = "lsm"))]
        Err(meanwhile_native::Error::Invalid(
            "build with --features lsm",
        ))
    };
    let result = match mode.to_str() {
        Some("upgrade-nodes") if args.len() == 1 => {
            let mut source = if backend == "sqlite" {
                Engine::open_slot(&path, "ro")?
            } else {
                open(&path, false)?
            };
            let dest = PathBuf::from(args.next().unwrap());
            open(&dest, true)?.upgrade_nodes(&mut source)?
        }
        Some("import") if args.len() == 1 => {
            let input = BufReader::new(File::open(args.next().unwrap())?);
            open(&path, true)?.import(input)?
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
            open(&path, create)?.execute(cmd)?
        }
        _ => return Err(usage.into()),
    };
    println!("{}", result);
    Ok(())
}

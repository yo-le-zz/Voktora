use voktora_plugin::{call, callback, export_plugin, json};

fn load() -> Result<(), String> {
    call("notify", json!(["Plugin chargé"]))?;
    call("register_command", json!(["Dire bonjour", callback(|_| {
        let _ = call("notify", json!(["Bonjour depuis Rust"]));
        json!(null)
    })]))?;
    Ok(())
}

export_plugin!(load);

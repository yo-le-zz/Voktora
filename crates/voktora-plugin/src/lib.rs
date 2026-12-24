//! SDK des plugins WebAssembly de Voktora (ABI « wasm1 », JSON dans les deux sens).
//!
//! ```ignore
//! use voktora_plugin::{call, export_plugin, json};
//!
//! fn load() -> Result<(), String> {
//!     call("notify", json!(["Bonjour"]))?;
//!     Ok(())
//! }
//! export_plugin!(load);
//! ```
//! L'appelé devient propriétaire de la mémoire d'un message reçu et la libère.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

pub use serde_json::{json, Value};

type Callback = Rc<dyn Fn(&[Value]) -> Value>;

thread_local! {
    static CALLBACKS: RefCell<HashMap<u64, Callback>> = RefCell::new(HashMap::new());
    static UNLOAD: RefCell<Option<Box<dyn FnOnce()>>> = RefCell::new(None);
}

#[cfg(target_arch = "wasm32")]
mod host {
    #[link(wasm_import_module = "voktora")]
    unsafe extern "C" {
        pub fn host_call(ptr: *const u8, len: usize) -> i64;
        pub fn log(level: i32, ptr: *const u8, len: usize);
    }
}

/// Envoie une ligne au journal du plugin (1 : information, 3 : erreur).
pub fn log(level: i32, text: &str) {
    #[cfg(target_arch = "wasm32")]
    // SAFETY : l'hôte lit `len` octets pendant l'appel, sans conserver le pointeur.
    unsafe {
        host::log(level, text.as_ptr(), text.len())
    }
    #[cfg(not(target_arch = "wasm32"))]
    eprintln!("[{level}] {text}");
}

/// Appelle une fonction de Voktora. `args` est un tableau JSON ; l'erreur de l'hôte est renvoyée en `Err`.
pub fn call(name: &str, args: Value) -> Result<Value, String> {
    let request = json!({"name": name, "args": args}).to_string();
    #[cfg(target_arch = "wasm32")]
    {
        // SAFETY : la requête reste valide pendant l'appel ; la réponse, allouée par `voktora_alloc`, nous appartient.
        let reply = unsafe {
            let packed = host::host_call(request.as_ptr(), request.len()) as u64;
            take((packed >> 32) as *mut u8, packed as u32 as usize)
        };
        if reply.is_empty() {
            return Ok(Value::Null);
        }
        let value: Value = serde_json::from_slice(&reply).map_err(|e| e.to_string())?;
        match value.get("__error").and_then(Value::as_str) {
            Some(error) => Err(error.to_owned()),
            None => Ok(value),
        }
    }
    #[cfg(not(target_arch = "wasm32"))]
    Err(format!("hôte indisponible hors de WebAssembly : {request}"))
}

/// Enregistre une fonction que Voktora pourra rappeler ; la valeur renvoyée se place dans les arguments de [`call`].
pub fn callback(function: impl Fn(&[Value]) -> Value + 'static) -> Value {
    CALLBACKS.with(|c| {
        let mut map = c.borrow_mut();
        let id = map.len() as u64 + 1;
        map.insert(id, Rc::new(function));
        json!({ "__fn": id })
    })
}

/// Fonction exécutée au déchargement du plugin.
pub fn on_unload(function: impl FnOnce() + 'static) {
    UNLOAD.with(|u| *u.borrow_mut() = Some(Box::new(function)));
}

fn handle(request: &[u8], load: fn() -> Result<(), String>) -> Result<Value, String> {
    let message: Value = serde_json::from_slice(request).map_err(|e| e.to_string())?;
    match message["op"].as_str() {
        Some("load") => load().map(|()| Value::Null),
        Some("invoke") => {
            let id = message["id"].as_u64().ok_or("rappel sans identifiant")?;
            // Cloné avant l'appel : un rappel peut en enregistrer un autre ou être imbriqué.
            let function = CALLBACKS
                .with(|c| c.borrow().get(&id).cloned())
                .ok_or("rappel inconnu")?;
            let payload = message["payload"].as_array().cloned().unwrap_or_default();
            Ok(function(&payload))
        }
        Some("unload") => {
            if let Some(function) = UNLOAD.with(|u| u.borrow_mut().take()) {
                function();
            }
            Ok(Value::Null)
        }
        _ => Err("requête inconnue".to_owned()),
    }
}

/// Réserve un tampon de `len` octets pour l'hôte.
pub fn alloc(len: usize) -> *mut u8 {
    Box::into_raw(vec![0u8; len.max(1)].into_boxed_slice()) as *mut u8
}

/// Reprend un tampon créé par [`alloc`].
///
/// # Safety
/// `ptr` doit venir de `alloc(len)` (ou `len == 0`) et ne plus être utilisé ensuite.
pub unsafe fn take(ptr: *mut u8, len: usize) -> Vec<u8> {
    let slice = std::ptr::slice_from_raw_parts_mut(ptr, len.max(1));
    // SAFETY : garanti par l'appelant.
    let mut data = unsafe { Box::from_raw(slice) }.into_vec();
    data.truncate(len);
    data
}

/// Traite une requête de l'hôte et renvoie la réponse empaquetée (utilisé par [`export_plugin!`]).
///
/// # Safety
/// Mêmes conditions que [`take`].
pub unsafe fn dispatch(ptr: *mut u8, len: usize, load: fn() -> Result<(), String>) -> i64 {
    // SAFETY : garanti par l'appelant.
    let request = unsafe { take(ptr, len) };
    let reply = handle(&request, load).unwrap_or_else(|e| json!({ "__plugin_error": e }));
    let bytes = reply.to_string().into_bytes();
    let out = alloc(bytes.len());
    // SAFETY : `out` vient d'être réservé avec cette longueur.
    unsafe { std::ptr::copy_nonoverlapping(bytes.as_ptr(), out, bytes.len()) };
    (((out as u64) << 32) | bytes.len() as u64) as i64
}

/// Exporte l'ABI « wasm1 » ; `load` est une `fn() -> Result<(), String>` exécutée au chargement.
#[macro_export]
macro_rules! export_plugin {
    ($load:path) => {
        #[unsafe(no_mangle)]
        pub extern "C" fn voktora_alloc(len: usize) -> *mut u8 {
            $crate::alloc(len)
        }

        /// # Safety
        /// Appelé par l'hôte avec un tampon issu de `voktora_alloc`.
        #[unsafe(no_mangle)]
        pub unsafe extern "C" fn voktora_free(ptr: *mut u8, len: usize) {
            drop(unsafe { $crate::take(ptr, len) });
        }

        /// # Safety
        /// Appelé par l'hôte avec un tampon issu de `voktora_alloc`.
        #[unsafe(no_mangle)]
        pub unsafe extern "C" fn voktora_plugin_dispatch(ptr: *mut u8, len: usize) -> i64 {
            unsafe { $crate::dispatch(ptr, len, $load) }
        }
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    fn load() -> Result<(), String> {
        Ok(())
    }

    #[test]
    fn requests_are_routed() {
        assert_eq!(handle(br#"{"op":"load"}"#, load), Ok(Value::Null));
        let marker = callback(|args| json!(args[0].as_i64().unwrap_or(0) * 2));
        let request = json!({"op": "invoke", "id": marker["__fn"], "payload": [21]}).to_string();
        assert_eq!(handle(request.as_bytes(), load), Ok(json!(42)));
        assert!(handle(br#"{"op":"invoke","id":99}"#, load).is_err());
        assert!(handle(b"{", load).is_err());
    }

    #[test]
    fn buffers_round_trip() {
        let ptr = alloc(3);
        // SAFETY : tampon réservé juste au-dessus avec la même longueur.
        assert_eq!(unsafe { take(ptr, 3) }, vec![0, 0, 0]);
    }
}

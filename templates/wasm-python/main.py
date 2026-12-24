def on_load(api):
    api.notify("Plugin chargé")
    api.register_command("Dire bonjour", lambda *_: api.notify("Bonjour depuis Python"))

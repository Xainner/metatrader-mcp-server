# Aurum Sentinel — avisos de Telegram y vigilante del runner

Dos piezas con el mismo bot de Telegram (solo envío; no recibe comandos):

| Pieza | Dónde corre | Qué hace |
|---|---|---|
| Avisos (`metatrader_automation.notify`) | PC de MT5, dentro del runner | Inicio y parada, señales en sombra, órdenes enviadas o rechazadas, posiciones cerradas con resultado, parada diaria, errores repetidos y recuperación, resumen de descartes cada hora y resumen del día anterior a las 00:00 UTC. |
| Vigilante (`watchdog.py`) | Servidor Linux (casa3090) | Lee el latido que el runner escribe por SSH cada minuto y avisa si pasan `stale_seconds` sin latido, y otra vez cuando vuelve. No abre puertos ni tiene acceso a la cuenta. |

El envío a Telegram se hace en segundo plano: un fallo de red no detiene el runner. Todo queda además en el diario SQLite.

## Configuración en la PC

`secrets/aurum-sentinel.json` (privado, fuera del repositorio, solo accesible por el usuario):

```json
{"bot_token": "<token de BotFather>", "chat_id": 123456789}
```

Después de enviar un mensaje al bot desde tu cuenta, `python -m metatrader_automation notify-setup --secrets secrets/aurum-sentinel.json` guarda el `chat_id` y envía un mensaje de prueba.

Sección `notify` de `runner-config.json`:

```json
"notify": {
  "secrets_file": "secrets/aurum-sentinel.json",
  "skip_summary_minutes": 60,
  "heartbeat": {"ssh_host": "casa3090", "path": "/home/<user>/apps/aurum-sentinel/state/heartbeat.json", "interval_seconds": 60}
}
```

`Stop-Runner.ps1` ejecuta `notify-stop` antes de detener el proceso: envía el aviso y un latido `stopped`, para que el vigilante no lo trate como una caída.

## Instalación en casa3090

```bash
mkdir -p ~/apps/aurum-sentinel/state ~/.config/aurum-sentinel
cp watchdog.py ~/apps/aurum-sentinel/
cp aurum-sentinel.service ~/.config/systemd/user/
# config.json con bot_token, chat_id y heartbeat_file; chmod 600
systemctl --user daemon-reload && systemctl --user enable --now aurum-sentinel
```

Requiere `loginctl enable-linger` para seguir activo sin sesión abierta. Si casa3090 se apaga, nadie avisa de esa caída: el vigilante cubre la PC, no a sí mismo.

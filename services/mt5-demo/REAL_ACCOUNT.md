# Cuenta real MT5Real11

El adaptador admite DEMO y REAL de forma explícita. El nombre histórico de la carpeta, launcher o conector `metatrader-demo` no determina el modo. **Consultar `account_status`**: devuelve `account_mode`, `account_is_real`, `account_is_demo` y `account_server`. El alias `demo_status` devuelve los mismos valores reales; nunca marca una cuenta real como demo.

## Perfil y conexión

Iniciar sesión en la cuenta real desde el terminal MetaTrader 5. El adaptador usa esa sesión abierta: no introduce contraseñas, no cambia de cuenta ni selecciona otro servidor automáticamente. El nombre exacto esperado es **Exness-MT5Real11**; el argumento corto `MT5Real11` se normaliza a ese nombre exacto.

Desde el repositorio, usando el Python Windows del entorno instalado:

```powershell
& ..\.venv-0.7\Scripts\python.exe services/mt5-demo/demo_server.py --account-mode real --server MT5Real11 --check
```

La comprobación no envía órdenes y desactiva el supervisor durante ese proceso. Un error de modo/servidor indica que el terminal no tiene abierta la cuenta solicitada, no que haya que quitar la validación.

Para iniciar el MCP por STDIO, usar los mismos argumentos sin `--check`, o elegir el perfil de ejemplo:

```powershell
& ..\.venv-0.7\Scripts\python.exe services/mt5-demo/demo_server.py --config services/mt5-demo/real-config.example.json
```

El launcher estable `MCP/demo_server.py` transmite estos argumentos. Ejemplo del comando del conector Rinari, conservando el resto de sus permisos:

```text
C:\Users\Xainner\Documents\Trading\MCP\.venv-0.7\Scripts\python.exe -u C:\Users\Xainner\Documents\Trading\MCP\demo_server.py --account-mode real --server MT5Real11
```

La invocación sin esos argumentos conserva su configuración privada y el modo demo predeterminado. Este cambio en el repo no reconfigura las tareas de Agency ni el registro de Rinari automáticamente.

## Ajustes y estado

- El JSON admite `account_mode`, `expected_server` y, opcionalmente, `expected_login` (número de cuenta, no contraseña). Los parámetros CLI prevalecen sobre JSON. El perfil real exige servidor explícito; no basta con una variable de entorno que permita live trading.
- La identidad login/servidor queda vinculada durante la sesión. Se verifica el modo real/demo y el servidor en cada trabajo del puente y justo antes del envío. Si cambia la cuenta hay que reconectar.
- El núcleo recibe `risk.allow_live_trading=true` únicamente en modo real. Los otros límites de riesgo y validaciones del bróker permanecen como estaban; no se establecen nuevos importes en esta modificación.
- Estado real predeterminado: `MCP/data/state-real.sqlite3`; demo: `MCP/data/state.sqlite3`. No se copian solicitudes ni reglas demo a la base real. Todas las conexiones al mismo perfil real deben compartir su archivo de estado.
- El supervisor está deshabilitado por defecto en modo real. Puede habilitarse mediante `supervisor_enabled=true` en el perfil cuando se deseen reglas locales expresamente configuradas. No se crea ninguna regla por cambiar de modo.
- La ventana de duplicados permanece en 3 segundos. No se cambia SL/TP, frecuencia de Agency ni estrategia por seleccionar la cuenta real.
- No publicar configuración privada, cuentas, contraseñas, DB ni sesiones. El JSON de ejemplo solo contiene modo y servidor públicos.

## Validación del cambio

273 pruebas correctas y 39 pruebas de integración omitidas: incluyen configuración real explícita, servidor/cuenta incorrectos, modo incorrecto, API deshabilitada, propagación del flag al núcleo, estado que no etiqueta real como demo y comprobación sin supervisor. Las pruebas usan cuentas y envíos simulados; no envían operaciones reales.

Comprobación local del 27 de octubre de 2026: el terminal tenía abierta una cuenta demo; `--account-mode real --server MT5Real11 --check` la rechazó correctamente por modo incompatible. La conexión real queda pendiente de iniciar sesión en esa cuenta desde MT5. No se enviaron operaciones ni se reconfiguraron tareas/registro de Rinari.

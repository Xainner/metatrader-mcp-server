# Strategy Runner — estrategias propias, backtest y operación demo

Paquete `metatrader_automation` (en `src/`). Evalúa estrategias deterministas sobre velas cerradas de XAUUSDm, las prueba con datos históricos y, en la cuenta demo, abre las órdenes por el mismo cliente del MCP (`preview_order` → `place_market_order` con `request_id`, risk guard y estado compartido). Ninguna cifra de backtest o de modo sombra es una probabilidad de ganancia.

## Piezas

| Pieza | Qué hace |
|---|---|
| `strategies/` | `asian_breakout` (M15), `donchian_trend` (H1) y `ema_pullback` (M15). Cada una calcula columnas causales en `prepare` y lee una fila en `evaluate_at`. El backtest y el runner llaman exactamente a esos dos métodos. |
| `filters.py` | Horas bloqueadas (rollover 20–23 UTC, viernes desde las 19, lunes antes de la 01) y spread máximo. No hay filtro de noticias: se informa como `not_configured`. |
| `backtest.py` | Simulación barra a barra: entrada en la apertura siguiente, BUY al ask (apertura + spread de la barra), SL antes que TP si los dos caen en la misma barra, gaps al precio de apertura. Métricas en R, walk-forward por tramos y una línea base que invierte la dirección al azar. |
| `runner.py` | Un pase por estrategia y por vela cerrada (cursor persistente). Modos `shadow` (calcula, hace preview y registra; no envía) y `demo` (envía). |
| `journal.py` | SQLite con cada señal y la razón de cada decisión. Es aparte del `state.sqlite3` del MCP. |
| `report.py` | Decisiones del diario y deals reales del bróker agrupados por el magic de cada estrategia. |

Avisos por Telegram y vigilante del latido: ver [Aurum Sentinel](../aurum-sentinel/README.md).

El MCP demo expone `get_strategy_runner_report(days)` (solo lectura), para que Rinari revise señales, descartes, rechazos y resultados.

## Seguridad

- El runner **solo envía en cuentas demo**: comprueba el modo de la cuenta en cada pase y se detiene si no es demo. La configuración no puede activar `allow_live_trading`: se fuerza a `false` en el risk guard del núcleo.
- `request_id` estable por estrategia, símbolo, vela y dirección. Si el proceso se reinicia y vuelve a evaluar la misma vela, recibe el resultado guardado en lugar de enviar otra orden.
- Si no se pueden leer las posiciones abiertas, no hay entrada. Tampoco la hay con una posición abierta de la misma estrategia, una señal vieja (más de `stale_grace_seconds` desde el cierre), un precio que se alejó (`max_chase_ratio`), el límite diario de operaciones o la parada por pérdida diaria (`daily_loss_stop_pct` sobre el balance de inicio del día UTC).
- SL y TP quedan en el bróker. El runner no hace trailing ni cierres parciales, igual que el backtest.

## Uso, en este orden

Desde la carpeta privada del MCP (`Documents\Trading\MCP`), con MT5 abierto **en la cuenta demo**, Algo Trading habilitado y el paquete de esta rama instalado en `.venv-0.7`:

```powershell
# 1. Historial real del bróker (solo lectura)
.venv-0.7\Scripts\python.exe -m metatrader_automation export-data --timeframe M15 --start 2024-01-01 --out data\xauusdm-m15.csv
.venv-0.7\Scripts\python.exe -m metatrader_automation export-data --timeframe H1 --start 2022-01-01 --out data\xauusdm-h1.csv

# 2. Backtest de cada estrategia (walk-forward en 4 tramos y 20 semillas de línea base)
.venv-0.7\Scripts\python.exe -m metatrader_automation backtest --data data\xauusdm-m15.csv --strategy asian_breakout --config runner-config.json --out reports\asian.json

# 3. Comprobación sin órdenes
.venv-0.7\Scripts\python.exe -m metatrader_automation check --config runner-config.json

# 4. Modo sombra ("mode": "shadow"), unos días
.venv-0.7\Scripts\python.exe -m metatrader_automation --log-file logs\runner.log run --config runner-config.json

# 5. Revisión
.venv-0.7\Scripts\python.exe -m metatrader_automation report --config runner-config.json --days 7
```

Solo cuando el backtest y la sombra tengan sentido, cambiar a `"mode": "demo"` y quitar de `strategies` las que no pasaron. `export-data` imprime la mediana del spread: ajustar `filters.max_spread_points` con ese dato.

Cómo leer el backtest: `expectancy_r` y `profit_factor` deben quedar claramente por encima de `random_baseline` y mantenerse positivos en la mayoría de los tramos de `walk_forward`. Un total bueno que sale de un solo tramo es suerte o sobreajuste. Lo que el modelo no incluye: lotes redondeados, swaps y deslizamiento más allá del spread de la barra (se puede simular con `--slippage`).

## Configuración

`runner-config.example.json` documenta cada campo. `risk.core` se pasa tal cual al `RiskGuard` del núcleo (ver `src/metatrader_client/risk.py`). `state_db` debe ser el mismo archivo que usa el MCP, para que las reservas y los `request_id` se coordinen entre Rinari y el runner.

## Gráficos, registros e informes

Requieren el extra `reports` (`pip install ".[reports]"`: matplotlib y openpyxl). Todo se genera después de las decisiones del pase y se dibuja o envía en el hilo de fondo del notificador; un fallo de informes nunca bloquea una orden.

- `reports.charts`: PNG con velas, entrada, SL, TP y los indicadores de la estrategia (`chart_overlays`) en cada señal en sombra u orden enviada, y con la salida marcada al cerrar. Se envía a Telegram como foto; si el gráfico falla, llega el texto.
- `reports.csv`: `reports/decisiones.csv` (cada decisión final) y `reports/trades.csv` (cada cierre con entrada, SL, TP, salida, motivo, neto, R y saldo). UTF-8 con BOM, punto decimal.
- `reports.weekly_xlsx`: el primer pase de cada semana ISO envía `semana_<AAAA-Www>.xlsx` (Resumen, Operaciones, Decisiones, Saldo) y el gráfico de saldo de la semana anterior. La primera semana tras activarlo solo fija el cursor.

`llm` (opcional) añade un análisis en texto al resumen diario y al semanal. El runner calcula todas las cifras; el modelo solo las redacta. Si el texto contiene un número que no está en los datos, se descarta. El LLM nunca participa en señales, tamaños, órdenes ni límites. Endpoint compatible con OpenAI (OpenCode Go por defecto); el archivo de secretos lleva `api_key` y `base_url`, y cada informe envía una cabecera `x-opencode-session` estable.

## Lab de estrategias

Ninguna estrategia entra al runner sin pasar el lab. Cada candidata de `lab-plan.json` (parámetros fijos, sin ajustarlos a los datos) pasa por:

- backtest completo en R con el spread de cada barra y los filtros de entrada del runner;
- estadístico t, compras y ventas por separado, y cortes walk-forward;
- base aleatoria: mismas horas y distancias con dirección al azar; la estrategia debe superar a la mejor semilla;
- los últimos 12 meses por separado;
- la simulación en dinero de la cuenta real (lote mínimo, paso, tope del lote mínimo, ruina) y el saldo que necesitaría para que su operación típica quepa en el riesgo configurado.

Los criterios están en `metatrader_automation.lab.Criteria` y se fijan antes de correr; no se cambian para rescatar una candidata. Veredictos: `aprobada`, `edge sin cuenta` (tiene ventaja pero la cuenta es chica: ver saldo necesario) y `rechazada`.

```powershell
metatrader-strategy-runner export-data --timeframe H4 --start 2015-01-01 --out data/xauusdm-h4-long.csv
metatrader-strategy-runner lab --plan lab-plan.json --config runner-config.json --balance 100 --out reports/lab
```

Escribe `reports/lab/LAB.md`, `lab-ranking.csv` y `lab-results.json`. Conviene repetirlo con datos frescos cada mes y antes de cambiar la lista de estrategias del runner.

`lab-plan-intraday.json` prueba candidatas M1/M5 para la cuenta de 100 USD (`orb_breakout`, `vwap_pullback` y variantes intradía). En estas estrategias `max_stop` (USD por onza) descarta señales cuyo stop no cabe en la cuenta: con 0.01 lote (1 onza) es la pérdida en USD del lote mínimo, así que 8 equivale al 8% de 100 USD. `min_stop` descarta stops que serían casi solo spread. MT5 entrega como máximo 100000 velas por exportación (unos 3.5 meses en M1); para más historia hay que subir «Máx. barras en el gráfico» en el terminal.

## Filtro de noticias

`news` bloquea entradas nuevas alrededor de noticias de alto impacto (por defecto USD «High»: NFP, CPI, FOMC, etc.), de `before_minutes` antes a `after_minutes` después, y avisa por Telegram `announce_minutes` antes de cada una. Fuente: el calendario público de Forex Factory (`nfs.faireconomy.media/ff_calendar_thisweek.json`, solo la semana en curso), guardado en `cache_path` y refrescado como mucho cada `refresh_minutes`; si falla, se usa la caché. Sin calendario, `on_missing` decide: `allow` (sigue operando y avisa) o `block`. Las posiciones abiertas no se tocan: conservan su SL/TP del broker. El filtro no se puede probar en el backtest porque la fuente no da historial.

## Rondas (cuenta demo)

En modo `demo` el runner lleva rondas: cada intento que parte del mismo saldo. La ronda empieza con el saldo actual y termina cuando la cuenta recibe un depósito o retiro (operación de balance de MT5, p. ej. recargar la demo) o a mano con `metatrader-strategy-runner round-close --reason "meta alcanzada"`. De cada ronda se guarda saldo inicial y final, máximo, mínimo, drawdown máximo, operaciones, ganadas y neto; Telegram avisa al iniciar y al terminar, el resumen diario muestra la ronda en curso y el Excel semanal trae la hoja «Rondas».

## Runner sombra con cuenta virtual

Un segundo runner en modo `shadow` con `"paper": {"start_balance": 100}` opera una cuenta virtual contra las cotizaciones en vivo: abre una posición virtual por cada señal que habría enviado (volumen del preview, calculado sobre el saldo virtual) y la cierra cuando la cotización toca su SL o TP (al precio del nivel; las cotizaciones se leen en cada pase, cada ~10 s, así que un pico más corto puede no verse). Sirve para comparar en el mismo mercado otra variante de la estrategia sin enviar órdenes. Conviene darle su propio `journal_db`, `state_db`, id de estrategia y `notify.label`, sin `heartbeat`, y `notify.signal_messages: false` para no duplicar avisos de señales (sí avisa cierres virtuales y su resumen diario). `Start-Runner.ps1 -Name sombra -Config runner-config.shadow.json` lo arranca aparte.

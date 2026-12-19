# iGP Manager Bot

Bot 24/7 para iGP Manager con panel web en la barra lateral de Home Assistant.

## Qué hace
- **Entrenamiento automático** de piloto y boxes, cada hora justo tras la regeneración (hh:01:30 UTC).
  Garantiza que el piloto (y los boxes) estén al **100 % de salud en la salida** de la próxima carrera:
  salud tras entrenar + regeneración segura (85 %) de las horas restantes − 1 h de colchón ≥ 100.
- **Rasgo automático**: entrena el grupo más flojo del piloto y el atributo más bajo de cada miembro de boxes.
- **Calculadora de paradas** 24 h antes de cada carrera, con desgaste aprendido de tus carreras y las del podio.
- **Informe post-carrera** con posición, clasificación, vuelta rápida, tramos, pérdida en boxes y estrategia del podio.
- **Avisos** en el panel: estrategia sin guardar, bloqueo inminente, monoplaza, motor, contratos, DP sin gastar, sede…

## Previsores (v1.2)
- **Habilidades del piloto**: simula día a día el auto-entreno (salud → sesiones → barras de progreso → ganancia
  aprendida por barra), la atrofia por carrera y el reajuste de fin de temporada (`season_reset_pct`), y estima
  cuándo llega cada habilidad al 100 % o cuál será su máximo realista.
- **Plan de desarrollo del monoplaza** (solo recomendación): prioriza `car_priority`
  (por defecto aceleración, frenado, aerodinámica, conducción) y nunca recomienda `car_excluded`
  (refrigeración, fiabilidad). Proyecta DP de la sede de Diseño e investigación (`research_power`) hasta fin de temporada.
- **Calculadora avanzada**: en las 72 h previas descarga tus carreras anteriores en ese circuito (y el top 5),
  aprende desgaste por compuesto con caída por combustible, consumo, pérdida en boxes y una regresión del
  tiempo por vuelta (compuesto + desgaste + combustible). Simula cada estrategia vuelta a vuelta y optimiza
  el reparto de vueltas. Muestra las estrategias ganadoras en ese circuito.

## El bot nunca toca el diseño
El código bloquea cualquier petición de diseño, investigación, reglaje, estrategia, reparaciones, patrocinios
o fichajes. Solo puede iniciar sesión y entrenar. El reparto de puntos de diseño lo haces tú siempre.

## Garantía de tokens
El bot **solo** puede enviar dos peticiones: iniciar sesión y entrenar. Cualquier otra (curar, tienda,
compras…) se bloquea en el código antes de salir. Además compara tus tokens antes y después de cada
entrenamiento: si bajan, el auto-entreno queda bloqueado hasta que lo desbloquees desde el panel.

## Configuración
| Opción | Por defecto | |
|---|---|---|
| `username` / `password` | — | Tu correo y contraseña de iGP. Se guardan solo en tu Home Assistant. |
| `dry_run` | `true` | Simulación: calcula y registra, no entrena. Cámbialo en el panel o aquí. |
| `focus_mode` | `auto` | `auto` (grupo más flojo), `priority` (sigue `skill_focus_order`), `all`, `ability`, `mental`, `physical` |
| `skill_focus_order` | `ability,mental,physical` | Orden del modo `priority` |
| `season_reset_pct` | `0` | Reajuste extra de fin de temporada. El juego actual aplica la atrofia por carrera; déjalo en 0 salvo que veas lo contrario |
| `regen_safety` | `0.85` | Fracción de la regeneración anunciada que se da por segura |
| `race_margin_min` | `20` | Minutos antes de la salida en que la salud debe ser 100 % |
| `spare_ticks` | `1` | Horas extra de colchón |
| `min_tyre_end` | `10` | % mínimo de neumático al acabar cada tramo |
| `refresh_min` | `15` | Cada cuántos minutos se actualiza el panel |

## Notas
- El bot inicia sesión con tu cuenta. Si iGP solo admite una sesión a la vez, puede que tengas que
  volver a entrar en el navegador o la app; compruébalo el primer día.
- Si la sesión se cae, reintenta el inicio de sesión como mucho una vez cada 30 min.
- Usar automatización puede ir contra las normas del juego: el riesgo sobre la cuenta es tuyo.

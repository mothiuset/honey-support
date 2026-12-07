# Priority fixes

Documento vivo de propuestas pendientes. Mantener exclusivamente en la rama `proposal`; no fusionar este documento en `main`. Cada punto debe incluir criterios de aceptación y estado.

## PF-001 — Soporte nativo para paquetes de instalación ZIP

**Estado:** implementado (2026-12-07, `feat(procesos): paquetes .zip y .7z autorizados`); falta la validación con un paquete oficial real y una cuarentena real. **Prioridad:** alta.

### Contexto

El motor de procesos de instalación admite MSI y ejecutables locales, pero no tiene soporte nativo para paquetes ZIP. Adobe Acrobat Reader es un caso de uso de distribución de paquetes oficiales; se requiere confirmar la procedencia del instalador y resolver cualquier bloqueo de seguridad institucional con el administrador responsable antes de automatizar su instalación.

### Alcance

- Incorporar soporte de paquetes ZIP autorizados al modelo de procedimientos y a su interfaz, conservando compatibilidad con procesos existentes.
- Permitir seleccionar el instalador y sus recursos auxiliares dentro del paquete; conservar rutas relativas y argumentos específicos del fabricante.
- Validar integridad, firma y procedencia, impedir extracción fuera del directorio autorizado, limitar tamaño expandido y comprobar espacio disponible.
- Respetar los controles de seguridad del sistema; si se detecta cuarentena, eliminación o bloqueo, detener el proceso, informar el motivo y requerir resolución autorizada. No desactivar controles ni reintentar para sortearlos.
- Registrar resultados, códigos de salida y verificación de instalación. Gestionar archivos temporales de forma segura y conservar el paquete original.
- Mantener persistencia y reanudación sin duplicar instalaciones completadas.

### Criterios de aceptación

- [x] Un paquete ZIP legítimo y autorizado puede utilizarse en un procedimiento de instalación (real: `.zip` y `.7z` con un ejecutable firmado por Microsoft, `test_packages_real`).
- [x] Los paquetes dañados, rutas maliciosas, firmas no confiables y bloqueos de seguridad se gestionan con errores claros (`test_packages`; la cuarentena real queda pendiente).
- [x] Los procesos MSI/EXE existentes mantienen su comportamiento (ahora corren desde su carpeta en vez de System32).
- [x] Pruebas unitarias, integración y documentación de configuración y operación.


## Evidencia de validación — 2026-11-30

Compilación 0.2.0 / 6 (e75eefc). Prueba automática: PDF24 Creator 11.30.1 y VLC 3.0.24, ambos con salida 0 y comprobación posterior en registro; 4/4 pasos, 1 min 7 s, ejecución como administrador. No implica validación de otros instaladores ni de opciones específicas. El log general repite «Registro de acción ilegible: indice.jsonl». La pantalla final todavía ofrece marcar, omitir, continuar y reintentar aunque terminó. Una ejecución anterior quedó en 0/13 al encontrar un paso manual y mostraba un éxito engañoso.

### Ampliación PF-001 — ZIP y 7Z

- Admitir ambos formatos con un proveedor de extracción confiable; inventariar contenido sin ejecutar, seleccionar explícitamente el entrypoint y conservar la estructura de archivos auxiliares.
- Para paquetes legítimos y autorizados, gestionar un espacio de preparación aislado, conservar intacto el archivo comprimido original, ejecutar únicamente el entrypoint aprobado una vez por paso completado y limpiar únicamente artefactos temporales propios conforme al resultado y política de retención.
- Si se observa eliminación o cuarentena de un ejecutable (caso reportado de Adobe Reader), detener y mostrar diagnóstico; exigir resolución aprobada por seguridad institucional. No diseñar extracción o ejecución para evadir controles.
- [x] Pruebas ZIP/7Z, múltiples ejecutables, errores, cancelación, integridad del original y bloqueo de seguridad.

## PF-002 — Instancias y datos portables
**Estado:** implementado (2026-12-07, `feat(instancia)`): `/api/status` informa el ejecutable y si se usan los datos de Honey Check; dos copias con carpetas de datos distintas muestran cuál está abierta y dejan usarla o cerrarla de forma ordenada. Probado con dos procesos reales y nombres de prueba; falta probarlo con dos USB reales. **Prioridad:** alta.
- Mostrar ruta efectiva del ejecutable y datos; detectar conflicto entre copias local y USB y permitir cierre ordenado o selección explícita sin duplicar operaciones.
- [ ] Prueba con C: y F: simultáneos; ninguna ejecución usa silenciosamente una carpeta distinta.

## PF-003 — Preflight de permisos y dependencias
**Estado:** implementado (2026-12-07, `feat(procesos): comprobaciones previas`): instalador, SHA-256, arquitectura PE, paquete, espacio, comandos y administrador por paso, sin cambiar nada. **Prioridad:** alta.
- Validar elevación, existencia, integridad, espacio, arquitectura, conectividad cuando aplique y dependencias antes de cambios; informar bloqueos sin modificar políticas.
- [ ] Plan de preflight muestra fallos y pasos afectados antes de ejecutar.

## PF-004 — Integridad de estados y acciones
**Estado:** implementado (2026-12-07). **Prioridad:** alta.
- Separar ejecución verificada, confirmación humana, omisión y fallo; impedir confirmación arbitraria de pasos automáticos y fuera de orden; fijar versión incluso para plantillas originales y validar equipo al reanudar.
- [x] Un paso automático no puede aparecer ejecutado por una marca manual; ejecución finalizada no ofrece acciones inválidas (`test_procedure_states`, e2e).

## PF-005 — Estado global y progreso
**Estado:** implementado (2026-12-07); «ejecutando» y «cancelando» siguen siendo del motor de soporte. **Prioridad:** alta.
- Estados explícitos: pendiente, ejecutando, esperando intervención, reinicio pendiente, fallido, cancelando, cancelado, finalizado con omisiones y finalizado verificado.
- [x] 0/13 esperando técnico nunca muestra «Hecho y verificado»; 4/4 verificados muestra resultado correcto (`test_procedure_states`, e2e con captura).

## PF-006 — Centro de actividad y trazabilidad en vivo
**Estado:** implementado (2026-12-07, `feat(actividad)`): panel no modal en la barra de estado, registro detallado de `.msi` (`/l*v`) y «Exportar diagnóstico». Pendiente: separar en el detalle el log del fabricante del general. **Prioridad:** alta.
- Centro global accesible desde cualquier sección, no bloqueante, con procesos activos, paso actual, progreso real o indeterminado, duración, equipo, comando con secretos redactados, salida estándar/error, código de salida y registro por paso; permitir abrir detalle y volver sin perder contexto.
- Separar logs generales, del motor y del fabricante; soportar logs MSI cuando proceda; preservar resultados aunque se navegue a otra pantalla. No robar foco ni mostrar asistentes inesperados sin aviso; identificar pasos interactivos.
- [ ] Navegar mientras se instala PDF24/VLC y observar actividad sin interrumpirla; exportar diagnóstico con correlación de IDs y sin secretos.

## PF-007 — Lectura del índice de historial
**Estado:** implementado (2026-12-07). **Prioridad:** media.
- Excluir indice.jsonl de los registros individuales; leerlo como JSON Lines; tolerar líneas dañadas y reconstruir índice de forma segura.
- [x] No se repite «Registro de acción ilegible: indice.jsonl» al consultar historial válido (`test_run_journal`).

## PF-008 — Descubrimiento de paquetes y perfiles de instalación
**Estado:** implementado (2026-12-07, `feat(procesos): buscar instaladores`): escaneo recursivo con límites, tecnología por marcas (MSI, Burn, NSIS, Inno, InstallShield) con argumentos documentados como sugerencia, MST, Office Deployment Tool con su XML, `if_installed` y `ok_codes`. Falta validarlo con instaladores y un ODT reales; los scripts siguen yendo por un paso `command` con su intérprete. **Prioridad:** alta.
- Escanear carpetas recursivamente y clasificar instaladores, dependencias y recursos; mostrar candidatos y exigir selección si hay ambigüedad, nunca ejecutar todo EXE automáticamente.
- Directorio de trabajo configurable, por defecto carpeta del instalador; rutas relativas y variables de datos portables. Admitir CMD/BAT/PS1 autorizados con intérprete explícito, sin desactivar políticas.
- Perfiles por fabricante y versión: argumentos documentados, idioma, componentes, propiedades MSI, MST, archivos de respuesta y códigos de salida; no inferir opciones correctas únicamente de una heurística. Permitir detección previa de versión instalada y política explícita de omitir/actualizar/reinstalar.
- Office Deployment Tool: identificar setup.exe y configuration.xml correspondientes, mostrar configuración y recursos offline/online, permitir seleccionar XML y usar el modo /configure según documentación del fabricante, respetando licencias y política institucional. Validar ruta y dependencias. Ivanti: mantener manifiesto y recursos juntos; validar instrucciones institucionales.
- [ ] Una carpeta con varios setup.exe requiere selección o manifiesto inequívoco; un paquete Office usa su XML correcto y no depende de System32 como cwd; los parámetros y verificaciones se muestran antes de iniciar.

## PF-009 — Interfaz de procedimientos y editor visual
**Estado:** implementado (2026-12-07, `feat(procesos): editor visual`): formulario por pasos sobre el mismo texto que el JSON, agregar desde la carpeta de instaladores y revisión del borrador en el servidor (errores por campo, comandos y comprobaciones previas). E2E con capturas, incluido 390 px. **Prioridad:** alta.
- Constructor visual, importar carpeta, ordenar pasos, configurar argumentos, dependencias, verificaciones y previsualizar plan; conservar editor JSON avanzado. Etiquetas legibles, tabla responsive, sin barra superpuesta ni botones recortados.
- [ ] Crear y editar proceso sin escribir JSON; estado y acciones coherentes con cada paso.

## PF-010 — Cancelación y control de procesos
**Estado:** implementado (2026-12-07): además de cancelar, «Detener después de este paso» termina el paso en curso y se detiene limpio; «Continuar» reanuda sin repetir. Sin pausa aparte: detener y continuar cumplen ese papel en límites seguros. **Prioridad:** alta.
- Cancelación de pasos pendientes y cancelación cooperativa de ejecución activa; distinguir detener después del paso de cancelar ahora. Advertir que terminar un instalador puede dejar cambios parciales; no matar procesos ajenos. Gestionar árbol propio, timeouts y estados persistentes; reconciliar instalación antes de reintentar. Pausa solo en límites seguros.
- [ ] Cancelar antes/durante una instalación, conservar evidencia y reanudar sin duplicar pasos completados; ninguna promesa de rollback automático.

## PF-011 — Limpieza y retención de registros
**Estado:** implementado (2026-12-07, `feat(datos)`): «Limpiar el historial de Honey Support» con vista previa, filtros por antigüedad y estado, exportación a `.zip`, índice rehecho y registro de la limpieza; respeta lo activo, los procesos pendientes y los respaldos. **Prioridad:** alta.
- Permitir limpiar selectivamente historial, ejecuciones terminadas, logs y temporales propios, por fecha/estado/tamaño, con vista previa, confirmación y exportación opcional; proteger registros de ejecuciones activas, definiciones, instaladores y registros del sistema. Respetar políticas de auditoría y retención institucionales.
- [ ] Limpiar registros autorizados actualiza índice y UI, sin borrar datos activos ni binarios originales; registrar la operación de limpieza.


## Propuestas relacionadas

- [Windows Update](PROPOSAL-WINDOWS-UPDATE.md) — entregas 1, 2 y 3 implementadas el 2026-12-07; la 3 (directiva local) como excepción aprobada y acotada, probada solo en simulación.
- [OneDrive: diagnóstico y recuperación de sincronización](PROPOSAL-ONEDRIVE-SYNC.md) — implementado («OneDrive no sincroniza»); pendientes las validaciones reales con fallas.
- [Explorador de Windows: reparación profunda y optimización](PROPOSAL-EXPLORER-REPAIR.md) — implementado («El Explorador está lento o se bloquea», «Grabar un bloqueo»); pendientes las validaciones reales y la comparación entre dos equipos.

# Decisiones técnicas

Vigentes salvo las marcadas **(reemplazada)**, que se conservan para saber por qué no se vuelve a ellas. Una decisión nueva o cambiada se escribe aquí en el mismo commit que el código.

## Python, Starlette y PyInstaller

**Decisión:** Python 3.12, Starlette/uvicorn, Pydantic y PyInstaller en modo carpeta. **Motivo:**
validación tipada y esquema JSON desde los modelos, y acceso a Registro y API nativas sin
dependencias compiladas propias. **Alternativas:** Go o .NET darían un ejecutable menor, pero
habría que construir a mano la validación y el esquema que Pydantic ofrece. **Coste:** una carpeta
de unos 25 MB (`HoneySupport.exe` y `componentes\`); ver «Interfaz dentro del ejecutable».

## Starlette en lugar de FastAPI

FastAPI 0.162 incorpora un módulo de telemetría y exige `opentelemetry-api`, con exportadores que
pueden activarse desde variables de entorno. Sin el SDK no envía nada, pero el requisito es no llevar
telemetría, ni siquiera inactiva. La API local solo necesitaba rutas y validación, que Starlette y
Pydantic ya ofrecen. El empaquetado falla si entra un paquete de telemetría.

## Bandeja nativa en lugar de pystray

`pystray` es LGPLv3, y sus obligaciones de sustitución son difíciles de cumplir en un ejecutable
propietario de un solo archivo. Además arrastraba Pillow y `six`. `Shell_NotifyIcon` con `ctypes`
cubre lo necesario y también restaura el icono si el Explorador se reinicia. Coste: unas 300 líneas
propias de Win32, con pruebas reales. El empaquetado falla si entra una licencia copyleft.

## Ejecutable único en lugar de carpeta (reemplazada)

**Reemplazada** por «Interfaz dentro del ejecutable». El `.exe` único (`--onefile`) se
descomprimía en `%TEMP%` en cada arranque: lento, y los antivirus lo miran peor. No volver a él.

## WMI mediante subprocesos de PowerShell

**Decisión:** PowerShell 5.1 en subprocesos cortos, en lugar de COM dentro del proceso. **Motivo:**
un proveedor WMI colgado se puede matar de verdad; un hilo bloqueado en COM no. Falla por módulo sin
tumbar la aplicación. **Coste:** cerca de un segundo por lote y dependencia de PowerShell.

## Salida solo ASCII en PowerShell

Constrained Language no permite cambiar `[Console]::OutputEncoding` (comprobado). Se emite JSON con
escapes `\uXXXX`, de modo que el resultado no depende de la página de códigos.

## Eliminar `PSModulePath` de los subprocesos

Comprobado en este equipo: heredarlo de PowerShell 7 impide cargar los módulos de sistema de 5.1.

## Sin `-EncodedCommand`

Es la marca de muchos ataques y dispara detecciones de EDR. El comando queda en texto claro, auditable.

## Puerto 0 con socket propio

Evita la carrera de buscar un puerto libre y luego ocuparlo: uvicorn recibe el socket ya enlazado.

## Instancia única con mutex y evento

Sin archivos en el equipo: la segunda ejecución solo señala un evento y la primera abre su propia
interfaz. Ningún secreto pasa entre procesos. El sistema libera el mutex si el proceso muere.

Copias en carpetas distintas (PF-002): la primera publica en memoria con nombre de la sesión
(`Local\HoneySupport-Info`) su ejecutable y su carpeta de datos, nada más. Si la segunda usa otra
carpeta, el técnico elige: usar la abierta o cerrarla (evento `Local\HoneySupport-Exit`, el mismo
cierre ordenado que «Salir») y usar esta, que espera a tomar el mutex. Con la misma carpeta, o si
la abierta es elevada y no deja leer su información, se trae al frente como antes. Cualquier
proceso de la sesión ya podía cerrar la aplicación desde la bandeja: el evento no da más alcance.

## Renombrado sin reemplazo

`os.rename` en Windows falla si el destino existe y funciona en FAT32/exFAT, frecuentes en USB, donde
no hay enlaces duros. Así la escritura es atómica y nunca sobrescribe.

## Procedencia por valor

`Observed` impone que no exista un valor sin origen ni un desconocido sin motivo. Hace el JSON más
grande (630 KB en una prueba real con 236 programas), pero es el requisito central.

## Arquitectura por cabecera PE

Una primera versión deducía x86 de la vista WOW6432. Una auditoría con datos reales mostró productos
x64 clasificados como x86, porque instaladores de 32 bits los registran ahí. Solo la cabecera PE
verifica; lo demás es `probable`.

## Sin `Win32_Product`

Enumerarlo dispara verificaciones y reparaciones de todos los paquetes MSI.

## Interfaz sin framework (reemplazada)

**Reemplazada.** La primera interfaz eran tres archivos sin compilar. Hoy es React 18 con
TypeScript estricto, Redux Toolkit y CSS Modules, compilada con Vite y empaquetada dentro del
`.exe` ([arquitectura](architecture.md); diseño en `.agents/skills/honey-support-ui`). Siguen
vigentes la CSP estricta, nada de `innerHTML` y las fuentes del sistema (Bahnschrift, Segoe UI).

## Interfaz dentro del ejecutable

Un `.exe` único se descomprime en `%TEMP%` en cada arranque y los antivirus lo miran peor, así que
el programa sigue siendo una carpeta. Pero el técnico actualiza con frecuencia: el código y la
interfaz (1 MB) van dentro de `HoneySupport.exe`, y `componentes\`, que casi nunca cambia, lleva una
huella. Actualizar es reemplazar un archivo de unos 6 MB. Una huella distinta se detiene con un
aviso en lugar de fallar a medias. La actualización la hace el técnico; la aplicación sigue sin
llamadas salientes.

## Una sola pantalla para cada cambio

La pantalla de «plan» y el diálogo «Sí, ejecutar» eran dos confirmaciones del mismo cambio y
ninguna decía lo concreto: qué existe, qué está en uso, qué necesita administrador. La revisión
previa lo dice en una frase y una lista, y su botón lleva el nombre de la acción: esa es la
confirmación. El plan sigue sellado por dentro; los comandos quedan plegados.

## Administrador por acción, no por sesión

Relanzar todo Honey Support como administrador perdía la pantalla en curso y obligaba a repetir los
pasos. Un proceso elevado de una sola acción, con el aviso UAC, conserva la sesión del técnico y
su contexto. Ver [seguridad](security.md#permisos).

## Explorador de espacio en lugar de ECharts

El mapa de bloques no se leía en modo oscuro, se quedaba en un bloque vacío al pasar el nivel que
traía el análisis y solo se podía usar con ratón. Una lista por nivel con barras proporcionales
(SVG) se lee, se usa con teclado y ofrece analizar aparte la carpeta donde el análisis no bajó
más. ECharts era la dependencia más pesada de la interfaz.

## Inventario cancelado no se guarda

Un análisis cancelado por el técnico no es un inventario. Un análisis con fallos sí se guarda, como
`partial`: tiene datos reales y declara lo que faltó.

## Solucionadores, no comandos sueltos

El técnico rechazó herramientas que solo envolvían un comando (`gpupdate`, reiniciar la cola, SFC):
tardan, no dicen qué estaba mal y muchas veces no lo arreglan. Una herramienta de soporte parte de
un problema («La impresora no imprime»): diagnostica en segundos con comprobaciones en paralelo,
arregla solo la causa encontrada y verifica que el síntoma desapareció; si no, dice qué sigue. Los
comandos sueltos quedan como herramientas ocultas (`hidden=True`) que los solucionadores enlazan.
Lo que este equipo no puede reproducir (dominio, impresora física, red caída) se prueba con un
Windows simulado (`tests/simulated_windows.py`) cuyo estado cambia cuando el arreglo funciona; eso
no cuenta como validación real ([pruebas](testing.md)).

## Versiones de cada consulta

Un análisis largo se perdía al cambiar de pantalla y había que repetirlo. Cada ejecución se guarda
comprimida en `HoneySupport-datos\acciones`, con una línea de resumen en `indice.jsonl` para listar
versiones sin abrirlas. Al volver a una consulta se muestra lo que sigue en curso o su último
resultado, con sus versiones, «Actualizar» y qué cambió respecto de la anterior con los mismos
datos. Solo «Actualizar» la repite. Un cambio no se muestra de nuevo al volver: se revisa otra vez,
porque el equipo pudo cambiar desde entonces.

## Publicar desde el equipo del desarrollador

GitHub Actions en un repositorio privado consume minutos pagos, y no se van a pagar. `compilar.cmd`
compila para este equipo y deja solo la compilación nueva en `dist\HoneySupport` (conserva
`HoneySupport-datos`; una compilación a la vez y nada se toca con la app abierta, ver
[compilación](build.md)). `tools/publish.py` compila, prueba el `.exe` y reemplaza los archivos de la
versión `honey-support-latest`. El workflow queda solo para lanzarlo a mano. La descarga es la
última compilación **publicada**, no el último commit, y el README lo dice: el técnico usó varias
veces una descarga vieja creyéndola nueva.

## Número de compilación visible

Cada compilación lleva un número que siempre sube (`git rev-list --count HEAD`), el commit, la
fecha y si había cambios sin commit. La app lo muestra en el menú lateral y la página de descarga en
su título. La app no hace llamadas salientes, así que no puede saber si hay una más nueva: la
comparación la hace el técnico con esos dos números.

## Valores copiables y celdas de una línea

Seriales, IP, MAC, rutas y cifras se copian con un clic (`Copyable`); con texto seleccionado no
copia, así seleccionar sigue funcionando. Una celda de tabla ocupa una línea: lo largo se recorta
con «…» (las rutas por el principio, para ver el archivo) y se ve completo al pasar el puntero.
Las carpetas que administra Windows (`$RECYCLE.BIN`, `System Volume Information`, `Windows.old`)
dicen qué son y ofrecen solo su acción propia, en lugar de «Analizar» o «Abrir» que no llevan a
nada.

## Ejecutar donde está el técnico

Cada acción de un resultado era un enlace a la página de su herramienta: «Abrir en el Explorador»
llevaba a otra pantalla con un «Consultar». Ahora el botón decide por la herramienta
(`ActionButton`): lo **inmediato** (`instant=True`: abrir una carpeta, vaciar la caché DNS, una
página de prueba, exportar una clave) corre con el clic y un aviso dice cómo terminó; un **cambio**
abre su revisión en un panel lateral sobre la pantalla actual, su botón es la confirmación y el
resultado queda en el mismo panel (cerrarlo no detiene nada: sigue como aviso); solo una **consulta**
con resultado propio, o algo a lo que le faltan datos, abre su pantalla, donde empieza sola. Una
herramienta inmediata nunca borra ni pide administrador (`test_policy.py`). Tras un cambio, el
resultado de la pantalla avisa que quedó atrás y ofrece «Actualizar».

El Explorador se abría detrás de las demás ventanas: Windows no deja que un proceso en segundo plano
(el servicio) ponga una ventana al frente. Se busca la ventana que se abrió y se trae al frente
uniendo la entrada con la ventana activa (`shell.bring_explorer_forward`).

## Un periférico es un aparato físico

Windows parte un aparato en muchos nodos: un teclado con mouse y teclas multimedia aparecía como
nueve filas y el técnico creía que eran aparatos que no existen. El inventario lee el árbol de
dispositivos de `cfgmgr32` (incluidos los no presentes) y lo agrupa en el dominio, sin llamadas al
sistema (`domain/peripherals.group_devices`): por el contenedor que Windows asigna a cada aparato y,
para lo integrado, por el nodo padre. Nombre: el que reporta el propio aparato si el de Windows es
genérico. Lo no conectado se separa en emparejados por Bluetooth (quitarlos los desempareja: se
ofrece «Olvidar») y restos (se quitan con respaldo de sus controladores de terceros y se pueden
restaurar; Windows los vuelve a crear al reconectarlos). Las herramientas trabajan sobre el árbol
en vivo, no sobre el inventario, y nunca quitan algo conectado. Si el árbol no se puede leer, el
inventario vuelve a la lista de `Win32_PnPEntity`.

## Saber cuándo un resultado quedó atrás

«Programas por tamaño» leía el último inventario: un programa desinstalado seguía en la lista
aunque se actualizara. Ahora comprueba en vivo cuáles siguen instalados (Registro o carpeta del
paquete) y cuenta los instalados después del análisis. Además, una consulta puede declarar una
huella barata del estado que leyó (`SupportTool.state`: programas registrados, espacio libre con
1 GiB de tolerancia). Mientras su resultado está a la vista, la interfaz pregunta cada 8 s y al
volver a la ventana si cambió (`GET /api/support/runs/<id>/changed`), aunque el cambio se haya hecho
fuera de Honey Support, y ofrece «Actualizar».

## Almacenamiento: resumen aquí, detalle en Espacio en disco

La vista mostraba «Sin letra» en todas las unidades (por COM, `DriveLetter` llega como número: 67
es «C») y excluía los discos USB. Ahora cada unidad lleva su letra, su nombre, su uso y dos
acciones: **Abrir** (inmediata) y **Analizar espacio**, que lleva a Soporte > Espacio en disco. Esta
vista es el resumen; aquella dice qué ocupa cada carpeta. Los discos USB, tarjetas y FireWire van
en `storage.external` (sin guardar su serial: no son parte del equipo); `excluded` queda para los
virtuales y de red. Si Windows no da el fabricante se deduce del modelo, y si tampoco, se muestra
la marca de la controladora (`controllerVendor`, por su VEN_ PCI).

## Una sola tabla

`DataTable` es la única tabla de la interfaz (la comparación de versiones también la usa, con
`rowState`, `hideHeader` y `rowHeaders`). Tiene su propio desplazamiento: alto máximo según la
ventana, encabezado fijo y la barra horizontal siempre a la vista; cada celda en una línea, con
«…» si no cabe. Las barras de desplazamiento son de 6 px, sin carril, y se oscurecen al pasar el
puntero. `MetricCard` y `Notice` perdieron el borde lateral grueso: línea fina y tipografía.

## Controladores sin depender del texto de pnputil

`pnputil` escribe en el idioma de Windows: interpretar su texto se rompe en un equipo en inglés o
en español. Los paquetes de terceros se leen de `%SystemRoot%\INF\oem*.inf` (Windows guarda ahí
una copia de cada uno) con un lector de INF propio (`domain/drivers.py`): proveedor, versión,
fecha e identificadores de hardware de las secciones de modelos de x64. Los aparatos y sus
identificadores salen del árbol de dispositivos. Instalar desde una carpeta cruza cada `.inf` con
los aparatos de este equipo e instala solo lo que les sirve; después verifica que los que no
tenían controlador ya funcionan. `pnputil` solo se usa para actuar (agregar, exportar, quitar,
volver a buscar aparatos), por su código de salida.

## Elegir rutas con el diálogo de Windows

Una página no puede abrir el selector de carpetas de Windows ni conocer la ruta completa. El
servicio corre en el mismo equipo: `POST /api/pick` abre el diálogo nativo (carpeta o archivo)
con el navegador como dueño, lo trae al frente y devuelve la ruta elegida. Un parámetro con
`browse` («folder» o «file» y su filtro) muestra «Elegir…» junto a su campo; la marca la
interpreta la presentación (`formatters/browse.ts`), el dominio de la interfaz no la modela.


## Honey Support: otro nombre, los mismos datos

El producto se llamaba Honey Check. Cambian el ejecutable (`HoneySupport.exe`), la carpeta
portable, el paquete Python (`honey_support`), la interfaz, las variables de entorno
(`HONEY_SUPPORT_*`) y la descarga (`honey-support-latest`). No cambia lo que ya está escrito en
disco ni lo que otro ejecutable tiene que poder leer:

- **Carpeta de datos.** Una `HoneyCheck-datos` existente se usa donde está
  (`application/ports.data_directory`). Renombrarla fallaría con la app vieja abierta y dejaría a un
  `HoneyCheck.exe` de la misma USB sin sus datos; copiarla duplicaría inventarios y respaldos. Con
  las dos carpetas presentes gana la nueva y la antigua no se toca.
- **Identificadores de formato.** `honey-check.inventory`, `honey-check.index` y el prefijo
  `honey-check_` de los identificadores de inventario son contrato, no marca: el ejecutable anterior
  valida esos nombres, y con otros dejaría de ver los inventarios que escribe el nuevo en la carpeta
  compartida. Cambiarlos exigiría una versión del esquema y una migración.
- **Instancia única.** Honey Support toma también el mutex `Local\HoneyCheck-Instance` y vigila su
  evento: un `HoneyCheck.exe` abierto después trae al frente Honey Support, y si el viejo ya estaba
  abierto el nuevo avisa y no arranca encima de los mismos datos.
- **Compilación y descarga.** La primera compilación renombra `dist\HoneyCheck` a
  `dist\HoneySupport` con su carpeta de datos dentro. `publish.py` crea `honey-support-latest` y no
  toca `honey-check-latest`, cuyos archivos quedan para quien tenga esa versión.
- Las variables `HONEY_CHECK_EXE`, `HONEY_CHECK_SCREENSHOTS` y `HONEY_CHECK_API` se siguen
  aceptando como respaldo de las nuevas.
- El logo conserva las celdas, los colores, los degradados y la tipografía: el nombre se regeneró
  con los mismos contornos de Fredoka SemiBold a 60 px; «Honey» quedó byte a byte igual.

## Explorador y OneDrive: medir antes de reparar

Los dos solucionadores comparten los lectores (`infrastructure/support/shelldiag.py`): eventos de
fallos y cuelgues, extensiones del Shell (`windows/shellext.py`), estado del Shell
(`windows/shellprobe.py`) y recorrido sin descargar (`windows/cloudfiles.py`). Las reglas viven en
`domain/shell.py`, puras y probadas sin Windows. No se envuelven SFC, DISM ni el reinicio de
servicios como «reparación del Explorador»: cada arreglo tiene su evidencia.

- **Cuelgues:** `SendMessageTimeout(WM_NULL, SMTO_ABORTIFHUNG)` por ventana (una espera por hilo,
  no por ventana) y Wait Chain Traversal para nombrar qué espera cada hilo y qué proceso lo
  retiene. Los nombres de objetos de espera (pueden ser rutas de documentos) no se guardan.
- **Extensiones:** una de terceros se bloquea solo si el registro de Aplicación la culpa de dos o
  más fallos del Explorador en 14 días. Se usa la lista `Blocked` del usuario (la de HKLM afecta a
  todos; la de directivas no se toca). Un fallo aislado no es evidencia.
- **Búsqueda:** consulta directa a `SYSTEMINDEX` en un PowerShell aparte (si el índice se cuelga, se
  termina ese proceso), por prefijo y por subcadena, frente al recorrido de la carpeta. El término
  se valida y se escapa antes de armar el SQL. Si nadie puede afirmar que la carpeta está fuera del
  índice (sin regla que la abarque y sin respuesta del índice), no se afirma.
- **Reinicio del Explorador:** Restart Manager (vuelve con sus ventanas); si no atiende, se termina
  y Winlogon lo reabre con el usuario. Desde un proceso elevado nunca se abre un Explorador: quedaría
  como administrador. Lo que el Explorador reescribe al salir (vistas de carpetas) se borra con él
  cerrado.
- **OneDrive:** el cliente y `/reset` se lanzan aparte (`windows/launcher.py`): por `ctx.command`
  quedarían dentro del Job de Honey Support y morirían con él. El recorrido usa
  `RtlSetThreadPlaceholderCompatibilityMode` en su propio hilo para ver los marcadores sin
  hidratarlos.
- **En la revisión, nada en rojo:** lo que el solucionador corrige se muestra como aviso (en rojo,
  la revisión bloquea el botón). En el resultado, lo corregido queda como «… al empezar» y la
  verificación dice cómo terminó.
- **WPR y Process Monitor:** WPR viene con Windows; Process Monitor no se redistribuye (licencia de
  Sysinternals), así que solo se usa si el técnico lo copia y está firmado por Microsoft.

## Procesos de instalación: estados que no mienten

Una ejecución guardada tiene un estado global calculado de sus pasos (`ProcedureRun.status`): sin
terminar, espera al técnico, falta reiniciar, detenida por un fallo, cancelada, terminada con
omitidos y terminada. «Ejecutando» y «Cancelando» son de la acción en curso del motor.

- El técnico solo confirma pasos manuales y de reinicio, y solo el que sigue; omitir vale para
  cualquiera y queda registrado como suyo. Así un paso automático nunca aparece hecho por una
  marca.
- La ejecución guarda la definición con la que empezó (también una plantilla, que no tiene
  versión propia) y el equipo; reanudar con otra definición u otro equipo se rechaza.
- `ToolResult.outcome` deja que una herramienta diga su veredicto cuando una cuenta de
  verificaciones engañaría (antes, sin verificaciones, una acción de cambio se mostraba «Hecho y
  verificado» aunque esperara al técnico). `ActionLink.when` ofrece una acción solo en las filas
  donde vale; una ejecución terminada no ofrece ninguna.
- La revisión de `procedure.run` (PF-003) comprueba los pasos pendientes sin ejecutar nada:
  existencia, SHA-256, arquitectura PE (`domain/preflight.py`), paquetes ZIP, espacio y comandos.
  Un paso de instalación hace que esa ejecución pida administrador: casi todo instalador lo
  exige y, sin elevar, Windows rechaza los que lo declaran en su manifiesto (error 740).
- «Detener después de este paso» es una parada suave del motor (`RunContext.stop_requested`,
  `POST /api/support/runs/{id}/stop`), solo para herramientas `stoppable`: la herramienta la mira
  entre pasos. «Cancelar» sigue matando el árbol de procesos al instante.
- El índice de acciones (`indice.jsonl`) es una caché: no se lee como registro, sus líneas
  dañadas se descartan reescribiéndolo de una vez, y si falta se rehace desde los registros.

## Paquetes `.zip` y `.7z` en los procesos (PF-001)

- Sin dependencias nuevas: `zipfile` para ZIP y `tar.exe` de System32 (libarchive, en Windows 10
  1803 y posteriores) para 7Z. Si ese `tar.exe` no abre el `.7z`, se dice y se sugiere un `.zip`.
- Se inventaría antes de extraer y se rechaza el paquete entero ante una sola entrada peligrosa:
  extraer «lo que se pueda» dejaría un instalador incompleto.
- El instalador lo elige el proceso (`entry`) o es el único `.exe`/`.msi`; con varios no se
  adivina. Los scripts del paquete se listan pero se ejecutan con un paso `command` y su intérprete.
- La firma Authenticode es obligatoria por omisión en un paquete (`signature: optional` la vuelve
  un dato). Una firma que no corresponde al contenido se rechaza siempre.
- Un control de seguridad (cuarentena, directiva, WDAC) es `StepBlocked`: detiene el proceso aunque
  el paso sea opcional. Honey Support no ofrece ninguna vía para sortearlo.
- La preparación vive en `HoneySupport-datos\preparacion\<nombre>-<huella>`: reanudar no extrae de
  nuevo; se borra al terminar bien y queda como evidencia si falla.
- Todo instalador (paquete o suelto) corre desde su propia carpeta, no desde System32.

## Restricciones de Windows Update: diagnosticar, no editar (propuesta, entrega 1)

Se implementa solo la primera entrega de la propuesta de Windows Update. (Reemplazado en parte:
la edición de la directiva local se aprobó después; ver «Directiva local de Windows Update».)

- Catálogo cerrado en `domain/update_policies.py` con el significado de cada valor. «No
  configurada» (no existe) y «deshabilitada» (0) se distinguen; un 0 no se muestra como
  restricción.
- El origen se afirma con evidencia: el `Registry.pol` de una GPO aplicada (copia en
  `Group Policy\History`, nombre y vínculo del historial de la extensión de Registro), el de la
  directiva local o la configuración MDM. Sin evidencia, «desconocido o residual»; una fuente
  ilegible se nombra, no se toma como ausencia.
- Sin `gpresult` ni RSoP por texto: dependen del idioma y de la conexión al dominio.
- «Windows Update no actualiza» trata la restricción como causa administrativa: no la rodea ni
  propone caché o DISM por ella; los códigos 0x8024002E y 0x80240025 se explican así.

## Directiva local de Windows Update: excepción acotada (entrega 3)

Aprobada por el responsable del proyecto el 2026-12-07 como excepción a «nunca escribir
directivas», y solo así:

- Solo `wupolicy_write.py`, solo `WindowsUpdate` y `WindowsUpdate\AU` de equipo
  (`WRITABLE_KEYS`), solo valores del catálogo. Quitar («no configurada») vale para todos; fijar
  un número, solo para los que no exigen otros valores a la vez (servidor, fechas de pausa,
  versión objetivo se pueden quitar, no fijar).
- Se escribe como Windows: la entrada del `Registry.pol` local (el resto del archivo, en su orden),
  el valor efectivo en el Registro y la versión de equipo en `gpt.ini`, y después
  `gpupdate /target:computer /force`. Así la directiva local y el valor efectivo no se
  contradicen y el siguiente ciclo de directivas no la revierte.
- Se niega si la gobierna una GPO de dominio (aunque su valor no restrinja) o MDM, si su origen
  es desconocido o si alguna fuente no se pudo leer: sin saber de dónde viene, no se cambia.
- Antes de escribir: copias de `Registry.pol` y `gpt.ini` en `respaldos` (comprobadas), y el
  registro del cambio con la entrada y el valor anteriores exactos. Justo antes de escribir se
  relee el archivo; si cambió desde la revisión, no se escribe. «Revertir» restaura solo si la
  entrada sigue como la dejó el cambio.
- Pruebas solo simuladas; la validación real queda pendiente en un equipo de laboratorio.

## Restricciones de Windows Update: pedir, no rodear (entrega 2)

Lo que administra el dominio o MDM se pide: `updates.policy_request` (oculta, una acción por
fila solo donde `requestable`) escribe la solicitud en `salidas` y no la envía. La revisión tiene
huella (directiva, valor, origen y GPO), así la vista guardada avisa cuando quedó atrás y
«Actualizar» muestra los cambios con el mecanismo común de versiones.

## Editor visual de procesos (PF-009)

El formulario y el JSON editan el mismo texto: nunca hay dos copias que reconciliar, y con un JSON
ilegible no se vuelve al formulario (se perdería lo escrito). La validación es la del servidor:
`POST /api/procedures/preview` valida con el mismo modelo que al guardar y devuelve errores por
campo, o los pasos con su comando y las comprobaciones previas, sin guardar ni ejecutar. La lista
de instaladores (`GET /api/procedures/installers`) reutiliza «Buscar instaladores». El adaptador
se conecta al servicio con `ProcedureService.attach`, así la aplicación no conoce el adaptador.

## Buscar instaladores y perfiles (PF-008)

La tecnología de un `.exe` sale de marcas en sus primeros 4 MB (`domain/installer_profiles.py`),
nunca de ejecutarlo. Los argumentos por tecnología son los documentados y se presentan como
sugerencia que el técnico confirma: un instalador puede cambiar los suyos. El XML de Office se lee
con el analizador estándar solo si no declara DOCTYPE ni entidades y mide hasta 256 KB. «Ya
instalado» se decide con lo registrado para desinstalar (nunca `Win32_Product`) y una política
explícita en el paso (`install`, `skip`, `update`); sin política, se instala como siempre.

## Centro de actividad y diagnóstico (PF-006)

El panel usa `/api/support/runs` y las ejecuciones que la pantalla ya sigue; consulta cada 2 s solo
abierto o con algo en curso. Un `.msi` sin `/l` propio se instala con `/l*v` en la carpeta de
salidas de la ejecución: sin ese registro un 1603 no se puede explicar. «Exportar diagnóstico»
empaqueta la ejecución, su registro (ya redactado) y solo adjuntos dentro de la carpeta de datos,
de hasta 20 MB cada uno.

## Limpiar el historial (PF-011)

Solo lo propio y regenerable: registros de acciones terminadas, preparación de paquetes sin un
proceso pendiente que la use (por el nombre del paquete) y salidas por subcarpeta de ejecución.
Respaldos, inventarios, procesos y registros de Windows quedan fuera por diseño, no por filtro. El
índice del historial se rehace de una vez; el diario usa un candado por carpeta, compartido entre
el motor y la limpieza. La limpieza queda en el historial como cualquier acción.

## Finales de línea fijos y Prettier dentro de `ui/`

`.gitattributes` fija LF (salvo `.cmd`): con `core.autocrlf=true`, habitual en Windows, el clon
quedaba en CRLF y `npm run format:check` fallaba en todos los archivos. La configuración de
Prettier vivía en `../../../prettier.config.mjs`, fuera del repositorio (monorepo anterior); ahora
está en `ui/prettier.config.mjs` con el mismo estilo. Un clon independiente compila sin nada más.

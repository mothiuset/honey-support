# Manual del técnico

## Hacer un inventario

1. Conecte la USB y abra `HoneySupport.exe`. El navegador se abre solo y aparece un icono de tarro
   en la bandeja del sistema, junto al reloj.
2. Pulse **Analizar equipo**. Cada celda del panal es una parte del inventario y se llena al
   terminar. Suele tardar menos de un minuto; la parte de software es la más lenta.
3. Al terminar verá el nombre del equipo y dónde quedó el archivo.
4. Salga con **Salir de Honey Support** o desde la bandeja, y expulse la USB de forma segura.

Si la USB ya tenía Honey Check, sus datos están en `HoneyCheck-datos`, dentro de la carpeta del
programa. Ponga `HoneySupport.exe` y `componentes` en esa misma carpeta: Honey Support usa esos
datos tal cual. Si Honey Check está abierto, ciérrelo antes desde la bandeja.

Cerrar la pestaña del navegador no cierra el programa. Para volver a entrar, haga doble clic en
el icono de la bandeja o abra de nuevo `HoneySupport.exe`.

## Leer el panal

| Celda | Significado |
| --- | --- |
| Miel sólida | Completo |
| Miel rayada, con «parcial» | Se leyó, pero faltan algunos datos |
| Roja, con «falló» o «sin respuesta» | No se obtuvieron datos de esa parte |
| Punteada, con «cancelado» | Se canceló antes de terminar |

Un inventario parcial sigue siendo válido: en el panel, **Qué no se pudo leer** indica qué faltó.
Haga clic en una celda para ver sus datos.

## Leer los datos

| Marca | Significado |
| --- | --- |
| Sin etiqueta | Lo informó Windows, SMBIOS o el Registro |
| `verificado` | Comprobado contra el propio archivo |
| `calculado` | Obtenido con una regla fija a partir de datos de Windows |
| `probable` | Candidato deducido: puede no ser correcto |
| *Sin dato* | No se pudo determinar; al lado aparece el motivo |

Pase el puntero sobre un valor para ver de dónde salió.

## Menú de la bandeja

Clic derecho en el icono: **Abrir Honey Support**, **Analizar equipo**, **Abrir la carpeta de
inventarios**, **Estado del servicio** y **Salir de Honey Support**.

## Si algo falla

**La carpeta no permite escribir o se retiró la USB.** El inventario queda en memoria y aparece un
aviso. En **Exportaciones**, escriba una carpeta local y pulse **Guardar en esta carpeta**, o use
**Descargar con el navegador**. No cierre el programa antes: lo que está en memoria se perdería.

**Muchas celdas en rojo.** Lo más probable es que una directiva bloquee WMI o PowerShell. Los
programas del Registro se siguen listando. Honey Support no intenta saltarse el bloqueo: consulte con el
administrador del dominio.

**Datos marcados como «requiere más permisos».** TPM y BitLocker dan más detalle si un
administrador ejecuta el programa. Solo hágalo si necesita ese dato y está autorizado.

**El programa no abre.** Windows puede bloquearlo por no estar firmado (SmartScreen, AppLocker o
WDAC). No desactive esas protecciones: pida autorización a quien administra el equipo.

**Nada ocurre al abrirlo por segunda vez.** Ya estaba abierto: se abrirá la misma ventana. Solo
puede haber una instancia por sesión de usuario.

**Otra copia abierta con otros datos.** Si abre Honey Support desde otra carpeta (por ejemplo, una
copia en `C:` y otra en una USB) mientras la primera sigue abierta, un aviso dice qué carpeta de
datos usa cada una y deja elegir: **Sí** usa la abierta, **No** la cierra de forma ordenada (como
«Salir») y abre esta, **Cancelar** no hace nada. Nunca quedan dos abiertas. La barra de estado
muestra la carpeta de datos; al pasar el puntero, la ruta del ejecutable, y «Datos de Honey Check»
si usa la carpeta anterior.

**Otro problema.** Revise `logs\honey-support.log` junto al ejecutable. No incluye seriales ni el
contenido del inventario, y sustituye su perfil de usuario y el nombre del equipo.

## Controladores

En **Soporte > Herramientas > Controladores** (y desde Hardware > Dispositivos con errores):

- **Controladores que faltan**: los aparatos conectados sin controlador o con error. Si Windows ya
  tiene uno que le sirve, **Reparar** lo reinstala; si no, dice el identificador del aparato para
  buscar su controlador.
- **Instalar controladores desde una carpeta**: **Elegir…** abre el diálogo de Windows; Honey Support
  lee cada `.inf` (también en subcarpetas), lo cruza con los aparatos de este equipo e instala solo
  los que sirven. La revisión dice cuántos sirven y para qué aparato; al final verifica que los que
  no tenían controlador ya funcionan.
- **Controladores instalados**: los de terceros con los aparatos que los usan; por fila
  **Respaldar**, **Reparar** y **Quitar** (con respaldo y **Reinstalar**). **Respaldar todos** antes
  de formatear.

## Periféricos

Cada aparato aparece una vez, con lo que hace debajo («teclado, mouse, teclas multimedia»); su
flecha muestra las partes que Windows registra. **No conectados** separa:

- **Emparejados por Bluetooth**: apagados o lejos. **Olvidar** los desempareja; para usarlos otra
  vez hay que emparejarlos de nuevo.
- **Ya no están**: se conectaron alguna vez. **Quitar** (uno o todos) respalda sus controladores en
  `HoneySupport-datos\respaldos` y los quita; nunca quita lo conectado. «conectado ahora en otro
  puerto» marca el mismo aparato usado desde otra entrada USB. El resultado ofrece **Restaurar**.

## Soporte

1. Abra **Soporte > Herramientas** y elija una. También se llega desde el inventario: una impresora
   ofrece consultar su serial o imprimir una prueba; un programa de este equipo, desinstalarlo o
   buscar sus restos.
2. Una consulta se ejecuta al pulsar **Consultar**. Un cambio primero se revisa: una frase dice qué
   va a pasar y, debajo, cada elemento con su estado (si existe, qué programa lo tiene abierto, si
   hace falta administrador). Si llegó desde un enlace (un programa, una selección de restos), la
   revisión ya está hecha. El botón lleva el nombre de la acción: púlselo y empieza. Cambiar una
   opción, como el modo de desinstalación, vuelve a revisar sola. Los pasos con el comando que
   usted podría escribir están en **Ver los pasos y comandos**.
3. Mientras corre verá qué está haciendo y puede **Cancelar**. Al terminar, una frase dice cuánto se
   logró; cada elemento dice qué pasó y, si algo falló, por qué y qué hacer. El código de Windows
   queda en **Detalles técnicos**. Las tablas tienen búsqueda y botones por fila; algunas permiten
   elegir varias filas y aplicar una acción a todas. Un clic sobre un valor (serial, IP, MAC, ruta,
   cifra) lo copia; arrastrar sigue seleccionando el texto. Lo que no cabe en una celda se recorta
   con «…» y se ve entero al pasar el puntero.
4. Las acciones de una fila o de un resultado se ejecutan sin salir de la pantalla: lo inmediato
   (abrir una carpeta, vaciar la caché DNS) corre con el clic y un aviso abajo a la derecha dice
   cómo terminó; un cambio abre su revisión en un panel a la derecha, con un solo botón. Cerrar
   el panel no detiene lo que corre. Después de un cambio, el resultado de atrás avisa que hubo
   cambios y ofrece **Actualizar**.
5. Una consulta no se pierde al cambiar de pantalla: al volver a la herramienta se ve lo que sigue
   en curso o el último resultado, con su fecha. **Actualizar** la repite con los mismos datos;
   **Versiones** abre cualquiera de las anteriores, y debajo del resultado **Cambios desde…** dice
   qué cifras cambiaron y qué carpetas crecieron o bajaron respecto de la versión anterior.
4. Si la acción necesita administrador, Windows lo pide al empezar, solo para esa acción: Honey Support
   no se reinicia y el resultado vuelve a la misma pantalla. Si cierra el aviso, no cambia nada.
   Puede escribir las credenciales de otro administrador: el Registro y las carpetas siguen siendo
   los de la sesión abierta.

**Desinstalar.** El modo normal usa el desinstalador del programa sin preguntas y después muestra
los restos para elegir cuáles eliminar. **Con el asistente** abre el del programa. **Forzado** lo
quita de raíz aunque el desinstalador falle o no exista: cierra el programa, detiene sus servicios,
intenta el desinstalador con límite de tiempo, quita su registro de Windows Installer y elimina
carpetas, accesos directos, Registro, inicio automático, servicios, tareas programadas y reglas del
firewall, con respaldo de cada cosa.

**Analizar espacio.** Cada disco físico aparece con su modelo, su tipo (NVMe, SATA, USB; SSD o HDD)
y sus particiones, cada una con su espacio libre. Marque las que quiera (de discos distintos se
recorren a la vez) o escriba una carpeta. Las particiones que Windows reserva (EFI, recuperación)
se muestran pero no se analizan. **Volver a leer** muestra una USB recién conectada.

**Sin red o sin internet.** La revisión recorre las capas en orden: adaptador, dirección IP,
router, DNS, salida a internet y proxy. La primera que falla es la causa; las de arriba dicen
«Depende de la capa anterior», así nunca se culpa al DNS de un cable desconectado. **Corregir la
conexión** hace solo lo que esa causa pide (habilitar o reiniciar el adaptador, renovar la IP,
vaciar la caché DNS) y vuelve a comprobar todo. Si el problema está en el router, el proveedor o
un firewall de la red, lo dice y no toca el equipo.

**La impresora no imprime.** Elija la impresora en la lista (la predeterminada primero). La revisión
dice si el servicio de impresión corre, si la impresora está marcada «sin conexión» o en pausa, qué
informa ella misma (papel, tóner, atasco, puerta), si responde en la red y si hay trabajos trabados.
**Corregir la impresora** arregla lo que depende del equipo, quita solo los trabajos trabados (no
los de otras impresoras) y, al final, imprime una página de prueba si la dejó marcada.

**Windows Update no actualiza.** La revisión muestra servicios, directivas de la empresa (por
ejemplo un servidor WSUS o el acceso bloqueado al usuario, que Honey Support nunca cambia), conexión,
reinicio pendiente, espacio libre y el último error traducido. **Corregir Windows Update** arregla
lo encontrado y busca actualizaciones de verdad para comprobarlo; si la búsqueda falla, su código
indica el arreglo siguiente (caché, almacén de componentes) y se vuelve a buscar. Los errores de
aplicaciones de la Tienda se muestran aparte: no son de Windows Update.

**Restricciones de Windows Update.** Lista cada directiva que cambia Windows Update en el equipo
(acceso del usuario, actualizaciones automáticas, servidor de la empresa, controladores,
aplazamientos, pausas y versión objetivo), qué hace y de dónde viene: la GPO de dominio por su
nombre y la unidad organizativa donde está vinculada, la directiva local o MDM. Si ninguna fuente
la explica, lo dice («desconocido o residual») en vez de adivinar. Honey Support no cambia
ninguna: la tabla dice dónde se cambia (GPMC, gpedit.msc o la consola MDM). «Windows Update no
actualiza» las muestra en su revisión y, si la causa es solo administrativa, no propone renovar la
caché ni reparar componentes.

En las filas que vienen solo de la directiva local de este equipo, **Quitar de la directiva
local** la deja como «no configurada»: revise el plan (respaldo, comando equivalente y
`gpupdate`) y confirme. Windows pide permiso de administrador. El resultado comprueba el valor
efectivo y ofrece **Revertir este cambio**, que la devuelve exactamente a como estaba si nadie la
cambió después. Si la directiva la aplica el dominio o MDM, o no se sabe de dónde viene, no se
cambia aquí.

En las filas que vienen de una GPO de dominio o de MDM, **Pedir excepción** deja en `salidas` una
solicitud (`.txt` y `.json`) con el equipo, la directiva, su valor, qué hace, la GPO y su vínculo,
para entregarla a quien la administra; no se envía nada. Al volver a la herramienta se ve la última
revisión; si una directiva o su origen cambió desde entonces, lo avisa y **Actualizar** la repite
mostrando qué cambió.

**Windows dañado.** Primero revisa en segundos el almacén de componentes; DISM corre solo si está
dañado. Después SFC revisa los archivos del sistema; el avance se ve en vivo, porque puede tardar
de 10 a 15 minutos. El resultado dice cuántos archivos reparó y cuáles no pudo; si quedó alguno,
repara el almacén y pasa SFC otra vez. Si hay un reinicio pendiente, pide reiniciar antes de
empezar, porque Windows no repara en ese estado.

**El Explorador está lento o se bloquea.** Si la lentitud es al buscar o al abrir una carpeta,
elíjala y escriba parte del nombre que busca: se mide la consulta al índice de Windows Search y el
recorrido de la carpeta, y el resultado dice si la demora está en el índice, en el disco, en que la
carpeta no está indexada o en el propio Explorador. Si una ventana no responde, la revisión dice a
qué espera y qué proceso la retiene. Si el registro de eventos muestra que una extensión de otro
programa hizo fallar al Explorador al menos dos veces, se bloquea solo esa (para este usuario, con
respaldo `.reg`) y el resultado ofrece **Desbloquear**. El Explorador se reinicia con sus ventanas.
Las vistas de carpetas y la caché de miniaturas se borran solo si usted lo marca. Activar Windows
Search o reconstruir el índice se ofrecen como acción aparte, porque piden administrador; reconstruir
deja las búsquedas incompletas mientras reindexa. Si el bloqueo sigue, **Grabar un bloqueo del
Explorador** graba con WPR mientras usted lo reproduce y deja el `.etl` en `salidas` para Windows
Performance Analyzer. Si copia `Procmon64.exe` de Microsoft en `HoneySupport-datos\herramientas`,
también graba con Process Monitor (Honey Support no lo descarga ni lo incluye).

**OneDrive no sincroniza.** Revisa el cliente y su cuenta, que Windows tenga registrada la carpeta
y el filtro de archivos en la nube, las directivas de la empresa (con el valor y su equivalencia en
Mbps) y recorre las carpetas sin descargar nada: lo que tiene nombre, ruta o tamaño que OneDrive no
admite queda en una tabla para que lo cambie. Si OneDrive está cerrado, lo abre como el usuario de
la sesión, aunque Honey Support esté como administrador. **Probar una subida real** escribe un
archivo pequeño, mide cuánto tarda en subir y lo borra (queda unos días en la Papelera de
OneDrive); si no sube, reinicia OneDrive y repite. **Restablecer OneDrive** se ofrece solo si eso
no basta: no borra archivos, pero vuelve a comparar todo con la nube y con muchos archivos tarda
horas.

**Las directivas no se aplican.** Al abrirla ya está el diagnóstico: controlador, puertos, hora,
canal seguro, SYSVOL, `Registry.pol`, errores de directivas y su servicio, cada uno con su estado.
Si la causa se puede corregir desde el equipo, el botón **Corregir y aplicar directivas** corrige
solo eso, aplica y verifica. Si no (sin red al controlador, puertos bloqueados), el botón queda
bloqueado y la lista dice qué revisar.

**Eliminar insiste.** Si la Papelera no puede, Honey Support cierra lo que usa la carpeta (primero con
el aviso de cierre de Windows; si no responde, termina el proceso), recupera los permisos guardando
antes los originales en un `.acl`, y si algo de Windows la sigue reteniendo, la deja programada para
el próximo reinicio. El resultado dice cuál de esas vías funcionó.

Cada ejecución queda en **Soporte > Historial**. Los respaldos (`.reg`, `.cer`, `.acl`, `.xml`) están en
`HoneySupport-datos\respaldos`; lo enviado a la Papelera se recupera desde la Papelera de Windows.

## Procesos de instalación

En **Soporte > Procesos de instalación** hay tres plantillas: equipo recién formateado, oficina y
firma digital. **Personalizar** abre el editor; al guardar queda como versión nueva y las
anteriores se conservan.

- El **Formulario** arma el proceso sin escribir JSON: cada paso con su tipo, título, identificador
  y los campos de ese tipo; **Subir**, **Bajar** y **Quitar** lo reordenan, y **Desde la carpeta
  de instaladores** agrega el paso que propone «Buscar instaladores». **Editar como JSON** muestra
  el mismo proceso en texto (lo que cambie en uno se ve en el otro).
- Debajo, **Así se ejecutaría** revisa el borrador sin guardarlo ni ejecutar nada: los pasos con su
  comando equivalente y lo que impediría cada uno. Un dato inválido se marca en su campo.

- Copie los instaladores a `HoneySupport-datos\instaladores` (la ruta del paso es relativa a esa
  carpeta). Un `.msi` se instala en silencio con `msiexec`; un `.exe` con los argumentos del paso.
  Cada instalador corre desde su propia carpeta, donde suele buscar sus archivos auxiliares.
- **Buscar instaladores** recorre `instaladores` (o una subcarpeta) sin ejecutar nada y propone un
  paso por instalador: reconoce la tecnología (MSI, WiX Burn, NSIS, Inno Setup, InstallShield) y
  sugiere sus argumentos silenciosos documentados, usa la transformación `.mst` de la misma carpeta
  y reconoce Office Deployment Tool (`setup.exe` junto a su XML), con lo que el XML instala y
  `/configure "archivo.xml"`. Los argumentos son una sugerencia: confírmelos con el fabricante.
  Si una carpeta trae varios instaladores, lo dice y usted elige; nunca se ejecutan todos.
- En un paso de instalación, `"if_installed": "skip"` con `"detect": "nombre"` omite el paso si el
  programa ya está; `"update"` con `"min_version"` lo omite solo si ya tiene esa versión o una
  mayor. `"ok_codes": [2]` acepta códigos de salida que el fabricante documenta como éxito.
- Un paquete `.zip` o `.7z` oficial también sirve. **Revisar un paquete de instalación** lo lista
  sin extraer ni ejecutar nada, dice si se puede extraer con seguridad y qué instalador trae, y deja
  el paso listo para copiar con su SHA-256. Si trae varios instaladores, indique cuál en `entry`.
  Al ejecutarlo, Honey Support lo extrae en `HoneySupport-datos\preparacion` (el paquete no se
  toca), comprueba la firma del instalador (sin firma válida no lo ejecuta, salvo
  `"signature": "optional"` en el paso) y borra lo extraído si terminó bien; si falló, lo deja
  para revisarlo.
- Si el antivirus pone en cuarentena el instalador o una directiva lo bloquea (caso visto con
  Adobe Reader), el proceso se detiene en ese paso aunque sea opcional y lo explica. No lo
  reintente hasta que el responsable de seguridad confirme que el paquete está autorizado: la
  excepción se gestiona en la consola del antivirus o de directivas, no en Honey Support.
- Antes de empezar, la revisión comprueba cada paso pendiente sin cambiar nada: que el instalador
  esté y tenga el SHA-256 del proceso, que sea de la arquitectura del equipo (un instalador de 64
  bits no corre en Windows de 32), que un paquete se pueda extraer y diga qué instalador usar, el
  espacio para extraerlo y que los comandos existan. Lo marcado en rojo bloquea el botón y dice en
  qué paso. Si hay instaladores, Windows pide permiso de administrador solo para esa ejecución.
- **Ejecutar** hace los pasos automáticos y se detiene en el primer paso manual o reinicio. Marque
  el paso como hecho en la tabla y pulse **Continuar el proceso**.
- Un paso obligatorio que falla detiene el proceso; corrija la causa y use **Reintentar lo que
  falló**. Un paso opcional que falla queda omitido con su motivo.
- Las ejecuciones pendientes aparecen abajo con **Continuar**, aunque haya reiniciado el equipo.
- Solo se marca el paso que sigue, y **Marcar como hecho** solo existe en los pasos manuales y de
  reinicio: un paso automático se cumple ejecutándolo. **Omitir** sirve para cualquiera y queda
  dicho que lo omitió usted. El resultado distingue lo comprobado por Honey Support de lo que
  usted confirmó, y un proceso que espera al técnico nunca dice «hecho».
- Mientras un proceso corre, **Detener después de este paso** deja terminar el paso en curso y se
  detiene limpio: nada queda a medias y **Continuar** sigue desde el siguiente. **Cancelar** corta
  ahora, y el paso interrumpido avisa que pudo quedar a medias.
- Una ejecución terminada ya no ofrece acciones. Una cancelada guarda lo hecho y el paso
  interrumpido avisa que pudo quedar a medias. Una ejecución solo continúa en el equipo donde
  empezó y con la misma definición, aunque después guarde otra versión.

## Centro de actividad

En la barra de estado, **Actividad** (o «1 acción en curso») abre un panel que no tapa la pantalla:
lo que corre arriba, con su paso actual, una barra de avance, la duración y la última línea del
registro, y lo último que terminó. **Ver detalle** lleva a la ejecución en el Historial; Esc o
**Cerrar** lo cierran. En el detalle, **Exportar diagnóstico** guarda en `salidas\diagnosticos` un
`.zip` con la ejecución, su registro y lo que dejó en su carpeta de salidas (por ejemplo, el
registro detallado de un `.msi`) para quien revise el caso. No se envía nada.

## Limpiar el historial

**Soporte > Datos de Honey Support > Limpiar el historial de Honey Support** borra lo que Honey
Support escribió y ya no se usa: registros de acciones terminadas más antiguos que los días que
elija (todas o solo las que tuvieron problemas), carpetas de preparación de paquetes que ningún
proceso pendiente necesita y, si lo marca, salidas antiguas. La revisión dice cuánto se borra y qué
se respeta. Por omisión exporta antes los registros a un `.zip` en `salidas`. Nunca toca respaldos,
inventarios, instaladores, procesos sin terminar, lo que está en curso ni registros de Windows.

## Tratamiento de los archivos

Los inventarios contienen seriales, nombres de equipo, direcciones MAC e IP y rutas que pueden
incluir nombres de usuario. Trátelos como información institucional. Honey Support no los envía a
ningún lugar; compartirlos es decisión de usted.

## Comparar dos análisis

En **Historial**, elija dos inventarios y pulse **Comparar**. Verá los cambios de hardware y
sistema, y los programas nuevos, retirados y actualizados.

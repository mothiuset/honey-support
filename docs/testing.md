# Pruebas y compatibilidad

Este documento separa lo simulado de lo ejecutado de verdad. **Que una marca aparezca en las
pruebas con mocks no significa que Honey Support se haya probado en un equipo de esa marca.**

## Tipos de prueba

| Tipo | Ruta | Qué es real | Qué es simulado |
| --- | --- | --- | --- |
| Unitarias con mocks | `tests/unit` | Reglas y módulos | Respuestas de WMI, Registro y archivos |
| Integración con mocks | `tests/integration` | Coordinador, API con seguridad, JSON en disco | Respuestas del sistema |
| Windows real | `tests/windows` | PowerShell, WMI, Registro, sockets, mutex, bandeja | Algunos datos de análisis en las pruebas de servidor |
| Navegador real | `tests/e2e` | Edge o Chrome, servidor HTTP | Análisis con datos ficticios |
| Empaquetado | `tests/packaging` | El `.exe` construido, en caja negra, contra el Windows del equipo | Nada |

## Cobertura de los escenarios

| Escenario | Dónde | Tipo |
| --- | --- | --- |
| Acer, HP, Lenovo, Dell y pcSmart | `test_hardware_collectors` | Mock |
| Relleno de SMBIOS en equipos ensamblados | `test_hardware_collectors` | Mock |
| DDR4 y DDR5, uno o varios módulos; sin deducir por frecuencia | `test_hardware_collectors` | Mock |
| Discos SATA y NVMe; HDD; incierto | `test_hardware_collectors`, `test_domain` | Mock |
| Exclusión de USB aunque figure como fijo | `test_hardware_collectors` | Mock |
| Windows 10 y 11, ediciones y LTSC | `test_system_collectors` | Mock |
| Aplicaciones x86 y x64 | `test_software_collector` | Mock |
| Sin `InstallLocation`; rutas incorrectas; por usuario | `test_software_collector` | Mock |
| Versión y ruta de ejecutables reales | `test_real_adapters` | Real |
| Firma real; ruta hostil tratada como dato | `test_real_adapters` | Real |
| Constrained Language (simulado dentro de la sesión) | `test_real_adapters` | Real |
| Errores de WMI y permisos insuficientes | `test_*_collectors`, `test_scan_and_store` | Mock |
| Clase y espacio de nombres inexistentes; acceso denegado | `test_real_adapters` | Real |
| Puertos ocupados; apertura y cierre del servidor | `test_server_real` | Real |
| Recuperación tras un fallo de arranque | `test_server_real` | Fallo simulado, socket real |
| Instancia única | `test_lifecycle_real`, `test_executable` | Real |
| Bandeja con sus cinco opciones | `test_tray_real` | Real; opciones elegidas con el mensaje de Windows |
| Desaparición del directorio | `test_lifecycle_real`, `test_usb_removal` | Real, con unidad `subst` |
| Exportación JSON válida; sin sobrescribir | `test_scan_and_store`, `test_executable` | Mock y real |
| Escritura interrumpida | `test_scan_and_store` | Fallo simulado, disco real |
| Datos parciales y recuperación | `test_scan_and_store`, `test_usb_removal` | Mock y real |
| Tiempos límite y cancelación | `test_scan_and_store`, `test_real_adapters` | Mock y real |
| Seguridad de endpoints | `test_http_security`, `test_server_real` | Aplicación real |
| XSS con nombres de programa | `test_ui` | Navegador real |
| Salida limpia y temporales eliminados | `test_executable` | Real |
| Ruta con espacios y acentos | `test_executable` | Real |
| Motor de soporte: confirmación, administrador, plan de un uso, un cambio a la vez, secretos | `test_support_engine` | Mock |
| Acción como administrador en otro proceso: tubería autenticada, registro en vivo sin secretos, cancelación, aviso rechazado | `test_elevated_worker` | Tubería real; el proceso elevado es un hilo (el aviso UAC no se automatiza) |
| Quién usa un archivo y cerrarlo (Restart Manager, terminar consola); Program Files pide administrador | `test_removal_real` | Real, con un proceso que deja abierto un archivo de la prueba |
| Códigos de Windows traducidos, GUID comprimido de MSI, HKCU de otro usuario | `test_support_programs` | Puro |
| Discos con sus particiones; varias unidades analizadas y combinadas | `test_support_volumes`, `test_real_adapters` | Discos simulados; lectura real del disco del sistema |
| Escenarios de punta a punta con Windows simulado: dominio (hora, Registry.pol, canal seguro, tickets, controlador inalcanzable, puertos, error 1058) red (cable, Wi-Fi deshabilitado, APIPA, DHCP mudo, router, caché DNS, servidor DNS caído, sin salida, proxy) impresora (servicio detenido, sin conexión, pausa, trabajos trabados que se quitan o no, atasco, sin red, no instalada) Windows Update (servicio deshabilitado o por directiva, caché, almacén de componentes descubierto al buscar, código desconocido, sin conexión, poco espacio, errores de la Tienda, WSUS) y Windows dañado (sano, almacén dañado, archivos reparados, no reparables con segunda pasada, DISM sin origen, reinicio pendiente, CBS.log rotado, avance en vivo) | `test_scenarios_*`, `test_support_ui` | Simulación (`tests/simulated_windows.py`) que cambia de estado cuando un arreglo surte efecto |
| Directivas: causas (hora, Registry.pol, 1096, canal seguro), bloqueo sin controlador o puertos, respaldo y renombre de Registry.pol | `test_support_policies` | Dominio simulado; Registry.pol en una carpeta temporal |
| API de soporte con sesión, CSRF y códigos de error | `test_support_api` | Aplicación real, herramientas ficticias |
| Procesos: versiones, espera del técnico, reanudar, reintento explícito | `test_support_parts` | Disco real |
| Directiva local de Windows Update: quitar y revertir exacto, resto del archivo intacto, versión de gpt.ini, respaldos, dominio/MDM/desconocido/ilegible rechazados, dominio que no restringe, cambio concurrente, revertir sin pisar, valores que no se fijan, idempotente, fallo con registro previo, fila solo local; barrera de claves | `test_local_policy_write`, `test_policy` | Solo simulado: carpeta temporal y Registro falso |
| Windows Update: pedir excepción solo para dominio o MDM, archivo con GPO y vínculo, nada ejecutado, huella que cambia con la directiva | `test_update_policies` | Windows simulado |
| Editor de procesos: formulario sin JSON, agregar desde instaladores, reordenar, error por campo, revisión del borrador, mismo objeto en JSON, 390 px sin desborde | `test_support_ui::test_procedure_is_built_without_writing_json`, `test_support_api::test_procedure_draft_is_reviewed_without_saving` | Navegador real; servidor real |
| Buscar instaladores: tecnología por marcas, MST, Office con su XML (sin entidades), carpeta ambigua, sin salir de `instaladores`, «ya instalado», códigos de éxito | `test_installer_discovery` | Disco real; programas instalados simulados |
| Centro de actividad: contador, panel, ir al detalle y exportar diagnóstico | `test_support_ui::test_activity_center_follows_a_run_and_exports_its_diagnostic` | Navegador real, herramientas ficticias |
| Diagnóstico: JSON, registro y solo adjuntos propios; `.msi` con `/l*v` | `test_diagnostic`, `test_packages` | Disco real |
| Dos copias con datos distintos: cerrar la abierta y tomar el turno, usar la abierta, misma carpeta sin preguntar | `test_lifecycle_real::TestTwoCopies` | Dos procesos y objetos de Windows reales (nombres de prueba) |
| Limpiar el historial: vista previa sin borrar, solo lo antiguo y propio, preparación en uso respetada, respaldos intactos, exportación, solo con problemas | `test_housekeeping` | Disco real |
| Comprobaciones previas: instalador ausente, arquitectura, SHA-256, paquete ambiguo o peligroso, comando relativo, administrador pedido solo con instaladores | `test_preflight` | Disco real |
| Detener después del paso: limpio, reanudable sin repetir; solo herramientas que lo admiten | `test_procedure_states` | Disco real, motor real |
| Procesos: estado global, solo el paso que sigue y solo manuales como hechos, terminada sin acciones, cancelar y reanudar sin repetir, otro equipo rechazado, definición fijada | `test_procedure_states`, `test_support_ui` | Disco real, ejecutor simulado |
| Paquetes ZIP/7Z: rutas peligrosas, vínculos, cifrado, duplicados, bombas, tamaño falseado, ZIP dañado, SHA-256, firma ausente o alterada, varios instaladores, cuarentena, bloqueo WDAC que detiene aunque sea opcional, reanudar sin extraer de nuevo, cancelar, espacio, original intacto, revisión sin extraer | `test_packages` | Disco real, firma y comandos simulados |
| `.7z` creado y extraído con `tar.exe`, `.zip`, firma real de Microsoft y ejecución real del instalador desde su carpeta; uno sin firma rechazado | `test_packages_real` | Real (`where.exe /?`, no cambia nada) |
| Restricciones de Windows Update: `Registry.pol` (y dañado), no configurada frente a 0, origen de dominio, local, MDM o desconocido, aplazamientos, pausas, WSUS y usuario; GPO de dominio con servicios sanos sin proponer caché ni DISM; directiva que deshabilita Windows Update | `test_update_policies` | Puro y simulación del solucionador |
| Restricciones y su origen leídas en este equipo; `Registry.pol` local real | `test_update_policies_real` | Real, solo lectura |
| Índice de acciones: nunca leído como registro, líneas cortadas descartadas, rehecho si falta | `test_run_journal` | Disco real |
| SNMP: codificación y decodificación de respuestas | `test_support_parts` | Paquetes construidos en la prueba |
| Recorrido de carpetas sin seguir uniones | `test_support_parts` | Real, con unión creada por la prueba |
| Herramientas de lectura de soporte en este equipo | `test_support_real` | Real |
| Registro: escribir, exportar, borrar con respaldo; rechazo de directivas | `test_support_real` | Real, sobre una clave de HKCU creada por la prueba |
| Credencial: listar sin secreto y eliminar | `test_support_real` | Real, sobre una credencial ficticia creada por la prueba |
| Proceso con pasos automáticos y manual | `test_support_real` | Real |
| Cambio de nombre: `HoneyCheck-datos` se usa donde está, gana la nueva si hay dos, nada se crea al resolver | `test_data_directory` | Disco real (carpeta temporal) |
| Cambio de nombre: un HoneyCheck.exe abierto después activa Honey Support; Honey Support no arranca sobre uno abierto | `test_lifecycle_real` | Mutex y eventos reales con nombres de prueba (no el `HoneyCheck.exe` publicado) |
| La ventana de Edge se cierra al salir aunque Edge arranque con un lanzador (Edge 158) y la carpeta queda libre | `test_browser_real`, `test_executable` | Real, Edge instalado |
| Instancia elevada (mutex con integridad alta): cuenta como existente, sin fallo | `test_single_instance` | Simulado (el aviso UAC no se automatiza) |
| Reglas del Explorador y OneDrive: cadenas de espera, superposiciones, alcance del índice, veredicto de búsqueda, nombres, directivas en KB/s y Mbps, SQL del índice | `test_shell_rules` | Puro |
| Explorador: colgado (Restart Manager, Winlogon, sesión elevada), extensión culpable bloqueada y desbloqueada, un fallo aislado no basta, vistas con el Explorador cerrado, Search deshabilitado, carpeta fuera del índice, índice lento, sin respuesta, incompleto o roto y reconstrucción, unidades caídas, superposiciones, grabación WPR y Process Monitor firmado. OneDrive: cerrado (abierto como el usuario, también desde una sesión elevada), subida trabada hasta reiniciar, subida que nunca sube, nombres, directivas, elementos, filtro, raíz sin registrar, sin cliente o sin cuenta, fallos de su extensión compartidos con el Explorador | `test_scenarios_explorer`, `test_support_ui` | Simulación que cambia de estado; la API nativa del Registro se niega para que nada se escriba en este equipo |
| Wait Chain Traversal real (un hilo que espera un mutex de otro), ventanas del Explorador, extensiones del Shell, eventos, configuración de Search y consulta directa al índice, unidades de red, recorrido sin seguir uniones, marcadores de la nube, configuración de OneDrive | `test_shell_real` | Real, solo lectura |

## Dónde se ejecutó de verdad

| Entorno | Qué se ejecutó | Resultado |
| --- | --- | --- |
| Windows 11 IoT Enterprise LTSC 24H2, x64, portátil, usuario estándar | Todas las pruebas y el `.exe` con bandeja y navegador | Correcto |
| GitHub Actions `windows-2022` (Windows Server) | Pruebas y `.exe` | Solo si se lanza a mano: no corre en cada push desde 2026-11-07 |
| GitHub Actions `windows-2025` (Windows Server) | Pruebas y el `.exe` construido en `windows-2022` | Solo si se lanza a mano: no corre en cada push desde 2026-11-07 |

## Validaciones pendientes

Sin evidencia todavía, por falta de equipos. Son necesarias antes de declarar estable una versión:

- [ ] Windows 10, cualquier edición, incluida LTSC
- [ ] Equipo real Acer
- [ ] Equipo real HP
- [ ] Equipo real Lenovo
- [ ] Equipo real Dell
- [ ] Equipo real pcSmart o ensamblado
- [ ] Memoria DDR5 real
- [ ] Disco SATA y HDD reales
- [ ] Disco USB externo real conectado al analizar
- [ ] Extracción física real de la USB durante la ejecución
- [ ] Equipo con dominio y directivas reales
- [ ] AppLocker o WDAC reales (Constrained Language solo se simuló)
- [ ] Antivirus corporativo real frente al ejecutable sin firmar
- [ ] Clic físico sobre el menú de la bandeja (se envió el mensaje de Windows, sin ratón)
- [ ] Ejecución como administrador: detalle de TPM y BitLocker
- [ ] «Ejecutar como administrador» real: aviso UAC aceptado y cancelado, relevo de la instancia y
      apertura del navegador sin elevar (las pruebas cubren la API con un relanzador simulado)
- [ ] Interfaz 0.3 en el equipo del técnico: navegación, comparación, papelera y barra de estado
- [ ] Soporte con administrador: directivas (`gpupdate`), hora, canal seguro, SFC, DISM, punto de
      restauración, reinicio de Windows Update y limpieza de componentes
- [ ] Desinstalación real de un programa y búsqueda de restos (MSI, instalador propio y Store)
- [ ] Desinstalación forzada real con el desinstalador roto o ausente
- [ ] Acción de soporte con aviso UAC real: aceptado, cancelado y con credenciales de otro
  administrador (HKCU y AppData del usuario de la sesión)
- [ ] Eliminar una carpeta de Program Files sin sesión elevada (el caso del código 120)
- [ ] «Windows dañado» con daño real (solo se probó la revisión en este equipo sano y la
  simulación de DISM, SFC y CBS.log)
- [ ] «La impresora no imprime» con una impresora física de red y USB (solo se probaron las
  virtuales de este equipo y la simulación)
- [ ] «Sin red o sin internet» real: cable desconectado, Wi-Fi deshabilitado y DHCP caído (en
  este equipo solo se ejecutó con la red funcionando)
- [ ] «Las directivas no se aplican» en un equipo de dominio real: hora desfasada, canal seguro
  roto, Registry.pol dañado y controlador inalcanzable (solo se probó en grupo de trabajo)
- [ ] Quitar Office real (Click-to-Run con ODT y sin ella; MSI)
- [ ] Impresora de red real: SNMP, página de prueba, agregar por IP y vaciar cola
- [ ] Certificados reales de token (Andes, Certicámara, GSE): listar, exportar e instalar raíz
- [ ] Procesos de instalación con instaladores reales en `HoneySupport-datos\instaladores`
- [ ] Quitar y revertir una directiva local de Windows Update en un equipo de laboratorio (solo
      simulado: en el equipo de desarrollo nunca se escribe la directiva; su
      ExcludeWUDriversInQualityUpdate local debe seguir igual)
- [ ] «Restricciones de Windows Update» en un equipo de dominio con una GPO real que las aplique,
      con usuario estándar y con elevación de otra cuenta (en este equipo, sin dominio, solo se
      leyó una directiva local)
- [ ] Un paquete oficial real (`.zip` de Adobe Reader u otro autorizado) instalado de punta a punta,
      y la cuarentena real de un antivirus detectada (en este equipo solo corrió un `.7z` y un
      `.zip` con un ejecutable de Windows que no instala nada)
- [ ] Quitar restos de periféricos real (`pnputil /remove-device` y respaldo de un oem*.inf)
  y restaurarlos; solo se probó la agrupación y la lectura del árbol en este equipo y el
  quitado en la simulación
- [ ] «Olvidar» un aparato Bluetooth real (clásico y LE); solo se probó en la simulación
- [ ] Instalar controladores desde una carpeta en un equipo recién formateado (con aparatos sin
  controlador); se probó la lectura y el cruce en este equipo y la instalación en la simulación
- [ ] Quitar y reparar un controlador real (solo simulación)
- [ ] USB real con `HoneyCheck\HoneyCheck-datos` de una compilación anterior: abrir
      `HoneySupport.exe` en esa carpeta y ver inventarios, historial y procesos; abrir el
      `HoneyCheck.exe` publicado con Honey Support abierto, y al revés

- [ ] «El Explorador está lento o se bloquea» con una falla real: Explorador colgado reiniciado por
      Restart Manager y por Winlogon, una extensión real bloqueada y desbloqueada (que el Explorador
      respete la lista `Blocked` de HKCU), vistas de carpetas restablecidas y Windows Search
      deshabilitado o con el catálogo dañado (en este equipo, sano, solo corrieron la revisión y el
      diagnóstico completo sin cambios)
- [ ] «Grabar un bloqueo del Explorador» real con WPR y con Process Monitor (aviso UAC)
- [ ] «OneDrive no sincroniza» con fallas reales: cliente cerrado, subida real medida y
      reiniciada, `/reset`, CldFlt deshabilitado, cuenta de empresa con directivas y una carpeta con
      archivos solo en la nube (en este equipo hay una cuenta personal sana sin archivos en la nube)

Marque cada casilla solo con evidencia real, sin incluir datos del equipo en el repositorio.

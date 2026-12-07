# Propuesta: reparación profunda y optimización del Explorador de Windows

**Estado:** propuesta; no implementada.  
**Fecha:** 7 de diciembre de 2026.  
**Prioridad propuesta:** alta (impacto directo en la operación).  
**Área:** Soporte → Sistema → Explorador lento o bloqueado.

## 1. Problema y resultado esperado

Caso de campo anonimizado: Windows 11, búsqueda por nombre de carpeta (identificadores numéricos) dentro de OneDrive corporativo desde el Explorador nativo. La interfaz queda procesando durante aproximadamente 30 minutos según el reporte del técnico, incluso después de reconstruir el índice. Otro equipo del mismo modelo y configuración aparente responde correctamente. Se observaron resultados parciales mientras la interfaz continuaba buscando; no existe todavía una traza que demuestre la causa raíz. La equivalencia de versiones, perfiles, volúmenes, cantidad de archivos y políticas entre equipos debe comprobarse.

Objetivo: recuperar de forma duradera la capacidad de navegar, abrir carpetas, mostrar resultados y buscar por nombre dentro del Explorador nativo, tanto en NTFS local como en ubicaciones OneDrive representadas localmente. No sustituir Explorer por otro buscador como solución definitiva. No reducir arbitrariamente la cobertura para aparentar velocidad. La reconstrucción del índice, SFC, DISM y reinicios aislados no constituyen por sí solos la solución.

## 2. Diseño y flujo del solucionador

Reutilizar el motor de soporte, contratos SupportTool/ToolResult, historial y elevación por acción. Seguir AGENTS.md, docs/architecture.md, docs/security.md, docs/decisions.md y la skill UI existente; no añadir otro servidor, telemetría ni dependencias de red. Mantener esta propuesta en proposal; implementar en PR independiente.

El técnico elige ubicación y síntoma (búsqueda, apertura, navegación, menú contextual, miniaturas, cuelgue o lentitud general). Un preflight rápido y de solo lectura identifica componentes y muestra si conviene ejecutar pruebas profundas. El modo avanzado tiene captura acotada, progreso, cancelación y comparación con equipo sano. Una revisión previa sellada presenta la causa candidata, evidencia, acciones específicas, riesgo, impacto y respaldo. Aplicar únicamente cambios confirmados; repetir prueba después de cada corrección y detener escalamiento al recuperar el rendimiento.

No depender de que el técnico escriba comandos ni interprete manualmente cientos de eventos: ofrecer explicación accionable, detalles técnicos y exportación local para análisis posterior.

## 3. Diagnóstico diferencial y pruebas de referencia

Medir antes de cambiar nada; distinguir tiempo hasta primer resultado, hasta último resultado y hasta que la UI vuelve a responder. Registrar conteo, alcance, errores, uso de recursos, tiempo frío/caliente, repetición, versiones y estado del índice. Usar corpus sintético o consultas autorizadas sin incluir nombres reales en el informe exportado. No realizar una enumeración masiva sin límites.

| Prueba | Interpretación |
| --- | --- |
| Consultar SystemIndex directamente mediante proveedor OLE DB y API documentada (ISearchQueryHelper) | Si devuelve resultados correctos rápidamente pero Explorer se bloquea, investigar ruta Shell/renderizado/propiedades; no asumir daño del índice. Si falla, investigar catálogo, alcance o proveedor. |
| Comparar consulta por nombre frente a contenido y resultados mediante Explorer | Identificar si se activan filtros, contenido, vistas previas o búsqueda no indexada. |
| Enumeración local acotada de metadatos vs consulta del catálogo | Separar costo de recorrido NTFS del costo de búsqueda indexada; no seguir reparse points fuera del alcance ni hidratar archivos. |
| Buscar en C:, otro directorio del mismo volumen y raíz/subcarpeta OneDrive | Diferenciar fallo global, del volumen, de una biblioteca o del proveedor cloud. |
| Repetir con sincronización en pausa, después de guardar documentos, con autorización | Correlacionar actividad de OneDrive; una mejora no demuestra por sí sola el responsable. Restaurar estado inicial. |
| Mismo conjunto de prueba en otro equipo y otro perfil autorizado | Separar perfil, equipo y configuración. No crear ni eliminar perfiles sin autorización. |
| Navegación sin búsqueda, menú contextual, selección y vista previa | Identificar otros bloqueos del Shell fuera del indexador. |

La automatización debe usar API local documentada y sesión del usuario afectado (incluido el acceso al catálogo bajo sus permisos). Diferenciar mediciones automáticas del índice de mediciones reales de Explorer: registrar estas últimas mediante observación de UI autorizada o prueba guiada, nunca inferirlas de OLE DB. Las consultas deben tener alcance y límite explícitos, validar entradas y escapar la sintaxis; no enviar consultas a servidores externos.

## 4. Inventario técnico profundo

- Windows: edición, build/UBR, actualizaciones instaladas, reinicio pendiente, eventos Application Hang/Application Error/WER y canales Search, Shell y CloudFiles disponibles. Comparar con referencia sana y documentar diferencias sin atribuir automáticamente causalidad.
- WSearch: estado e inicio efectivo, catálogo mediante interfaces ISearchManager/ISearchCatalogManager e ISearchCrawlScopeManager cuando estén disponibles, alcance y exclusiones, número de elementos, estado/pausa, tamaño y ubicación de base, espacio, errores e historial de reconstrucción. Leer GPO/MDM/RSoP sin escribirlos. Diferenciar progreso activo, catálogo incompleto y fallo.
- Explorer: PID, sesión, hilo de UI, CPU, memoria, handles y E/S; ventanas y respuesta mediante SendMessageTimeout u otro mecanismo documentado y acotado, sin bloquear Honey Support. Distinguir UI no responde de búsqueda larga con UI funcional.
- SearchIndexer, SearchProtocolHost, SearchFilterHost, dllhost, SearchHost y OneDrive: árbol, sesión, versiones, firmas, actividad y correlación temporal. SearchHost no equivale al motor de búsqueda del Explorador.
- Shell: inventario de handlers COM, extensiones contextuales, iconos/overlays, property handlers, IFilters, thumbnail/preview handlers, accesos rápidos y destinos no disponibles. Registrar CLSID, ámbito, DLL, versión y firma; enumerar módulos cuando sea permitido. La presencia de un módulo no demuestra culpabilidad. Comparar diferencias con el equipo sano.
- Almacenamiento: tipo de medio, salud, latencia, cola, espacio, NTFS, errores de disco/volumen y filtros; identificar volumen real del catálogo y de los archivos. No ejecutar reparaciones del disco ni modificar filtros automáticamente.
- OneDrive/Cloud Files: raíz real, estado de placeholders y reparse tags, CldFlt, integraciones del Shell y errores disponibles. Reutilizar la propuesta OneDrive; no duplicar lógica ni descargar archivos masivamente.

## 5. Captura avanzada de bloqueos

Cuando el preflight no explique la demora, ofrecer captura reproducible de 20–60 s (duración configurable con máximo y cuota de espacio), iniciada antes de repetir la búsqueda:

1. Cadena de espera mediante Wait Chain Traversal, hilos/TID y dependencias de procesos, con muestreo limitado. Ausencia de cadena no descarta E/S, espera en kernel o saturación.
2. ETW con WPR disponible y autorizado: CPU, disk/file I/O, scheduling/context switches y proveedores pertinentes presentes en la versión instalada. Correlacionar inicio de consulta, primer resultado, espera y final; analizar ruta crítica, stacks, módulo, duración y tipo de espera con WPA. No activar captura global permanente ni detener sesiones ajenas.
3. Si Process Monitor/Process Explorer están disponibles por vía autorizada, ofrecer guía o importar evidencia seleccionada, sin descargar ni redistribuir ejecutables automáticamente. Filtros por proceso, duración y TID. QueryDirectory repetitivo, CreateFile lento, REPARSE o ACCESS DENIED son indicios contextualizados, no diagnóstico automático.
4. Si persiste sin evidencia suficiente, permitir al técnico exportar trazas locales redactadas para análisis especializado. Dumps solo como procedimiento excepcional autorizado, fuera del MVP, por sensibilidad del contenido de memoria.

La captura debe ser cancelable, acotada y no elevar todo el programa; preservar sus artefactos en la carpeta de datos. Resolver símbolos con recursos locales autorizados o análisis externo aprobado, sin llamadas salientes nuevas desde Honey Support. Informar cuando no sea posible obtener una pila fiable o atribuir la espera a una DLL.

## 6. Reparación profunda, escalonada y verificable

| Hallazgo confirmado | Reparación propuesta |
| --- | --- |
| Configuración del Shell o historial defectuoso, destino inaccesible | Restablecer únicamente opciones afectadas, corregir accesos rápidos identificados con aprobación; respaldar estado y verificar. No borrar todo el perfil. |
| Vista previa/miniaturas o extensión de tercero causa espera | Aislamiento reversible y selectivo de la integración no esencial, mediante opciones soportadas o desinstalador/reparador oficial autorizado; verificar mediante A/B y restaurar si no mejora. No desregistrar DLL masivamente ni alterar extensiones de seguridad o OneDrive a ciegas. |
| WSearch detenido o catálogo no disponible | Recuperar servicio si permitido; validar apertura y respuesta de SystemIndex. No neutralizar políticas. |
| Alcance, exclusión o modo de búsqueda erróneo | Corregir mediante API/UI oficial y plan aprobado, conservar ubicaciones ajenas (incluido Outlook). Optimizar nombres sin sacrificar contenido requerido por el usuario. |
| Catálogo inconsistente o corrupción acreditada | Reutilizar reconstrucción soportada del catálogo solo si pertinente; registrar progreso y completitud, prever horas de degradación temporal. Si ya fracasó, investigar causa previa al siguiente intento. No editar directamente Windows.db/Windows.edb ni forzar utilidades de reparación de base sin soporte específico para la versión. |
| Estado por usuario de Windows Search dañado | Evaluar procedimiento oficial de restablecimiento aplicable a la build, respaldar configuración y respetar política PowerShell; distinguir búsqueda de Inicio del problema de Explorer. No borrar todas las claves del perfil ni usar cambios de política de ejecución para sortear restricciones. |
| Integridad de componentes Windows afectada | Reutilizar solucionador existente «Windows dañado»: comprobaciones primero, DISM/SFC según evidencia, fuente local autorizada cuando corresponda y análisis de CBS/DISM; verificar funcionalidad y no solo exit code. |
| Problema Cloud Files/OneDrive demostrado | Delegar al solucionador OneDrive, priorizar recuperación no invasiva, preservar cambios pendientes, no eliminar placeholders ni resetear/reinstalar indiscriminadamente. |
| Problema de almacenamiento o filtros | Escalar con evidencia; reparación NTFS/firmware, EDR y controladores solo mediante procedimiento institucional y autorización específica. |
| Persistencia tras correcciones justificadas y evidencia de daño del SO | Preparar recomendación de reparación in-place de la misma versión de Windows, con compatibilidad, respaldo, BitLocker y espacio comprobados, ventana autorizada y plan de continuidad. Fuera de ejecución automática inicial. |

No usar paquetes universales de tweaks, cambios de prioridad de procesos, desactivación de protecciones, eliminación indiscriminada de cachés o registro, ni reinstalación masiva de AppX. No introducir cambios permanentes de GPO/MDM, antivirus/EDR, AppLocker, WDAC o controladores del sistema. Ningún reinicio inesperado. Reiniciar Explorer solo con autorización, en sesión correcta, comprobando operaciones activas y advirtiendo cierre de ventanas. Elevar exclusivamente acciones que lo requieran; no ejecutar el Shell elevado. Verificar después de cada intervención y preservar opción de revertir cambios propios cuando sea posible.

## 7. UI, evidencia y rendimiento

Pantalla reutilizando diseño y flujo de los solucionadores existentes: diagnóstico rápido, prueba comparativa, captura avanzada, causa candidata con evidencia y nivel de confianza, plan de reparación, progreso, resultados antes/después y seguimiento. No mostrar «reparado» por reinicio exitoso, SFC sin errores o reconstrucción iniciada.

Informe local versionado con tiempos y conteos por caso, alcance, diferencias de configuración, eventos y componentes afectados, cambios ejecutados, respaldo, reversión, verificación y dependencias. Exportación redactada: sin nombres reales de documentos, identificadores personales, tokens, rutas sensibles ni trazas brutas en GitHub. Si la captura no permite atribución, declarar causa indeterminada.

## 8. Criterios de aceptación

- [ ] Diagnóstico rápido con tiempo límite y cancelación; sigue funcionando aunque Explorer o una consulta COM estén bloqueados.
- [ ] Distingue catálogo rápido/UI lenta, búsqueda no indexada, catálogo dañado, fallo de perfil, latencia de volumen y problema cloud, con evidencia y resultados desconocidos explícitos.
- [ ] Captura acotada y comparación de dos equipos, sin recopilar archivos reales ni hidratar placeholders.
- [ ] Repara únicamente la causa acreditada o ejecuta prueba reversible aprobada; preserva directivas, seguridad, datos y ubicaciones de búsqueda.
- [ ] Caso reproducible: búsqueda por nombre o identificador en Explorer sobre corpus local y OneDrive, incluyendo subcarpetas y archivos a petición representados localmente; comparar resultados esperados y encontrados, sin falso éxito por resultado parcial.
- [ ] Objetivo propuesto para corpus indexado y equipo de referencia equivalente: primer resultado <= 2 s y búsqueda completa <= 5 s en al menos 95 % de consultas repetidas (al menos 20 por escenario), UI utilizable durante la búsqueda; medir frío/caliente por separado. Ajustar umbral únicamente con justificación de volumen y baseline; no prometer instantaneidad universal. Informar resultados fuera de objetivo.
- [ ] Validar persistencia después de cerrar/reabrir Explorer, nueva sesión o reinicio autorizado y nueva sesión de sincronización; repetir al menos al siguiente día operativo cuando sea viable. No afirmar reparación definitiva si no se verificó estabilidad.
- [ ] Sin pérdida de resultados, cambios sin sincronizar o regresiones en búsqueda de Outlook/otros directorios incluidos; pruebas de regresión según alcance.
- [ ] Pruebas unitarias y simuladas de decisiones, timeouts, elevación con otro usuario, cancelación, rollback y errores parciales; pruebas reales en Windows 11, HDD/SSD y OneDrive corporativo autorizados, separadas de simulaciones.
- [ ] Documentar operación y limitaciones, actualizar roadmap/decisiones con implementación y no fusionar esta PR de planificación.

## Referencias de implementación e investigación

- [Rendimiento de Windows Search](https://learn.microsoft.com/en-us/troubleshoot/windows-client/shell-experience/windows-search-performance-issues)
- [Recuperación de Windows Search](https://learn.microsoft.com/en-us/troubleshoot/windows-client/shell-experience/fix-problems-in-windows-search)
- [Consulta directa del índice: SQL y AQS](https://learn.microsoft.com/en-us/windows/win32/search/using-sql-and-aqs-to-query-the-index)
- [Proceso de indización](https://learn.microsoft.com/en-us/windows/win32/search/-search-indexing-process-overview)
- [Windows Performance Toolkit: rendimiento y capacidad de respuesta](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/optimizing-performance-and-responsiveness)
- [Análisis de CPU y esperas](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/cpu-analysis)
- [Process Monitor](https://learn.microsoft.com/en-us/sysinternals/downloads/procmon)
- [Propuesta relacionada: OneDrive](PROPOSAL-ONEDRIVE-SYNC.md)

Las guías oficiales son referencias de API y recuperación, no sustituyen la investigación de la causa específica. La eficacia deberá demostrarse con mediciones reales.

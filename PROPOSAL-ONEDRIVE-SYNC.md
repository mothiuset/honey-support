# Propuesta: diagnóstico y recuperación de sincronización de OneDrive

**Estado:** pendiente de revisión; no implementada.  
**Fecha:** 3 de diciembre de 2026.  
**Área propuesta:** Soporte → Microsoft 365 → OneDrive no sincroniza.

## Problema y objetivo

Se reportan carpetas que permanecen procesando archivos y modificaciones locales que tardan en llegar a la nube. No se dispone aún de evidencia del equipo afectado ni causa raíz confirmada. Diferenciar carga ascendente, descarga descendente, retrasos de visualización del Explorador y problemas específicos de Office o bibliotecas SharePoint. No prometer sincronización instantánea.

Crear un solucionador integrado en Honey Support (nombre de repositorio actual; conservar nombres internos existentes) que diagnostique en segundos cuando sea posible, identifique causas con evidencia, proponga únicamente acciones pertinentes y verifique resultados. No duplicar el motor de soporte, inventario, red ni componentes UI.

## Arquitectura y restricciones

- Seguir AGENTS.md, docs/architecture.md, docs/security.md, docs/decisions.md y la skill .agents/skills/honey-check-ui. Implementación futura mediante PR separada; este documento no se fusiona en main.
- Herramienta SupportTool en infrastructure/support/tools, registrada en composition.support_tools, con contratos tipados, revisión previa, motor de soporte, cancelación, timeouts, evidencias y ToolResult; reutilizar los resultados y componentes de la UI actual. No crear servidor, cliente de red, telemetría ni dependencias innecesarias.
- El diagnóstico básico es local y de solo lectura. Las comprobaciones de nube las realiza el técnico mediante OneDrive/Office/navegador autorizado, con confirmación registrada. No agregar llamadas salientes al producto ni modificar las pruebas que las prohíben. Cualquier futura integración Graph, prueba de red automática o telemetría requeriría decisión arquitectónica y de seguridad explícita.
- Resolver SID y perfil de la sesión afectada aunque la elevación use otra cuenta. Reiniciar o restablecer OneDrive exclusivamente en el contexto del usuario afectado; nunca lanzar su cliente como administrador.
- No alterar GPO, MDM, antivirus, EDR, AppLocker, WDAC, proxy corporativo, credenciales, permisos de bibliotecas ni registros del sistema. No desvincular cuentas, borrar archivos, cachés de Office, bases DAT ni placeholders automáticamente.
- Los informes se guardan localmente en HoneyCheck-datos mediante el historial existente; redactar UPN, tenant, rutas personales, URL de biblioteca y secretos al exportar. No incluir datos reales en el repositorio.

## 1. Diagnóstico

| Dimensión | Evidencia y tratamiento |
| --- | --- |
| Cliente | Ejecutable, versión, firma, proceso y sesión; detectar instalación por usuario o equipo y actualización disponible según referencia conocida; no inferir versión vigente sin consultar fuente oficial. |
| Configuración | Cuentas Business/personal y raíces sincronizadas a partir de metadatos locales documentados; no leer tokens ni bases internas sensibles. Estado pausado, errores y progreso mediante fuentes soportadas o confirmación del técnico. |
| Archivos | Enumeración acotada y cancelable de metadatos, reparse points, atributos de archivos bajo demanda, rutas/nombres incompatibles, cantidad de elementos y espacio; nunca hidratar placeholders ni recorrer junctions ajenos. Distinguir conteo parcial de total. |
| Bloqueos | Restart Manager cuando proceda y documentos abiertos; un bloqueo observado no prueba por sí solo que impida sincronizar. |
| Windows/Office | Versión de Windows y Office, espacio, consumo de CPU/disco/memoria del cliente durante intervalo acotado, errores/eventos disponibles, filtros de archivos en lectura. No limpiar caché ni detener seguridad. |
| Conectividad | Reutilizar diagnóstico de red local compatible con las políticas del repositorio; revisar proxy efectivo y evidencia de errores TLS/autenticación. WNS interviene en notificaciones remotas, no garantiza subida inmediata; no inferir fallo WNS por retraso. |
| Logs | LocalAppData/Microsoft/OneDrive/logs y settings del usuario correcto: inventario y extracción únicamente de formatos documentados y seguros. ODL/formatos opacos se registran como no interpretados; no inventar tamaños de cola. |
| Nube | Guiar revisión de OneDrive web, permisos, cuota, versiones de archivo, bibliotecas y estado del servicio Microsoft 365 por administrador autorizado; ausencia de acceso se marca como no verificado. |

El umbral habitual de 300.000 elementos es una referencia de rendimiento/compatibilidad y no una prueba de causa raíz; consultar requisitos oficiales para capacidades superiores. El tamaño máximo de archivo y la longitud de ruta descodificada se validan según la documentación vigente; evitar aplicar un único límite a rutas locales y remotas indistintamente.

## 2. Políticas de ancho de banda (solo lectura)

Consultar HKLM y HKU/<SID>/SOFTWARE/Policies/Microsoft/OneDrive, RSoP/gpresult cuando corresponda y procedencia MDM si existe evidencia. Los valores residuales no prueban origen ni vigencia. Diferenciar no configurada, configurada, no aplicable, denegada y desconocida.

| Valor | Ámbito documentado | Interpretación |
| --- | --- | --- |
| UploadBandwidthLimit | Usuario | Tope fijo de carga en KB/s; rango efectivo 50–100.000. |
| DownloadBandwidthLimit | Usuario | Tope fijo de descarga en KB/s; rango efectivo 50–100.000. |
| AutomaticUploadBandwidthPercentage | Equipo | Porcentaje 10–99 del rendimiento de subida; no combinar con límite fijo. |
| EnableAutomaticUploadBandwidthManagement | Equipo | Administración dinámica LEDBAT; reduce velocidad bajo congestión para no afectar otras aplicaciones. |
| FilesOnDemandEnabled | Equipo | Archivos bajo demanda; conservar configuración institucional, evitar hidratación masiva. |
| GPOSetUpdateRing | Equipo | Canal administrado de actualización; no modificar automáticamente. |

Mostrar DWORD en decimal y hexadecimal, unidades correctas y equivalencia estimada en Mbps (KB/s × 8 / 1000), origen demostrado y posibles conflictos. Ejemplo: 0x32 equivale a 50 KB/s (~0,4 Mbps) solo en políticas de velocidad fija; en una política porcentual significa 50 %. No interpretar cero o ausencia como un ajuste universal de rendimiento. Las preferencias no administradas deben ajustarse desde la interfaz oficial de OneDrive; si están bloqueadas, remitir a GPMC/Intune con evidencia. Reiniciar el cliente cuando corresponda para aplicar cambios autorizados. No escribir en Policies ni inventar claves de configuración.

## 3. Prueba funcional controlada

Pruebas guiadas con autorización, una carpeta de prueba elegida por el técnico y datos ficticios: crear TXT pequeño, verificarlo en web, modificarlo, comparar versión en web; repetir con Word/Excel cerrados y con guardado normal cuando corresponda; modificar desde web y verificar recepción local. Registrar timestamps con zona, duración, sentido, tamaño, resultado y evidencia de la versión, no solo iconos del Explorador. Eliminar únicamente archivos de prueba propios con confirmación. No usar archivos institucionales reales ni cargar automáticamente datos. Si no hay acceso a nube, resultado parcial, no verificado.

Distinguir: alta latencia con progreso; sin progreso observado; solo Office; solo biblioteca; solo carga; solo descarga; incidencia externa; causa indeterminada. Comparar antes/después con condiciones equivalentes y otro equipo cuando esté autorizado.

## 4. Recuperación condicionada

| Acción | Condición y verificación |
| --- | --- |
| Guiar reanudación y cierre normal de documentos | Pausa confirmada o bloqueo pertinente; evitar cierre forzado y preservar cambios. |
| Reiniciar cliente | Cliente sin progreso o cambio autorizado de configuración; cierre normal, reinicio como usuario, comprobar proceso y prueba funcional; no matar procesos ajenos. |
| Revisar velocidad | Límite observado; orientar ajuste en UI si no administrado, o elevar al administrador de políticas. No modificar Registro. |
| Actualizar | Versión incompatible o problema conocido confirmado; utilizar canal e instalador oficial autorizado, no descargar automáticamente. |
| Restablecer | Fallo persistente tras medidas menos invasivas; respaldar archivos locales críticos no sincronizados con autorización, comprobar espacio y sesión, ejecutar OneDrive.exe /reset desde ruta detectada y firmada; advertir nueva enumeración/sincronización completa y posible selección posterior de carpetas. No prometer rollback del estado interno ni cerrar como resuelto sin prueba web. |
| Escalar | Problema de servicio, permisos, políticas, cuota, red corporativa o causa sin evidencia; exportar hallazgos y pruebas pendientes. |

No reset ni reinstalación preventiva; no elevar OneDrive, no reiniciar Windows automáticamente. No usar eliminación forzada de programas como ruta de reparación. Toda acción debe pasar por plan sellado, confirmación, registro y verificación del motor de soporte.

## 5. Interfaz y trazabilidad

Reutilizar el patrón de solucionadores: resumen de salud, hallazgos por prioridad, políticas con unidades, acciones sugeridas y evidencia expandible. Estado de progreso real/indeterminado, cancelación, historial y comparación de diagnósticos. Distinguir reparación ejecutada, prueba local superada, confirmación web del técnico y resolución aún no verificada. No mostrar éxito por el mero código de salida de /reset.

## 6. Criterios de aceptación

- [ ] Detección local acotada y cancelable, con cliente ausente, detenido y varias cuentas, sin confundir perfil elevado.
- [ ] Interpretación de límites fijos, porcentajes, políticas ausentes/residuales y restricciones administradas; no se escribe ninguna política.
- [ ] Enumeración de placeholders sin hidratación ni lectura de contenido, rutas profundas y conteos parciales explícitos.
- [ ] Clasificación de evidencia y causa desconocida sin atribuciones inventadas ni inferencias a partir del icono solamente.
- [ ] Pruebas guiadas de carga/descarga y edición TXT/Office con comparación temporal y verificación web; resultados no verificados si falta evidencia.
- [ ] Reinicio/reset solo tras preflight, preservación de cambios pendientes y confirmación; validación posterior y cancelación segura.
- [ ] Historial y exportación redactada, sin llamadas salientes nuevas ni secretos; reutilización del motor y UI existentes.
- [ ] Tests unitarios y simulados para límites, errores, sesiones, bloqueos y cancelación; pruebas reales separadas en Windows 10/11 y cuenta corporativa autorizada. No marcar como validado hasta tener evidencia.
- [ ] Actualizar manual del técnico, roadmap y decisiones junto al código futuro cuando corresponda.

## Referencias oficiales

- [Proceso de sincronización](https://learn.microsoft.com/es-es/sharepoint/sync-process)
- [Directivas de OneDrive](https://learn.microsoft.com/en-us/sharepoint/use-group-policy)
- [Cambiar velocidad de carga y descarga](https://support.microsoft.com/es-es/onedrive/change-the-onedrive-sync-app-upload-or-download-rate)
- [Restricciones y limitaciones](https://support.microsoft.com/en-us/onedrive/restrictions-and-limitations-in-onedrive-and-sharepoint)
- [Configuración óptima](https://learn.microsoft.com/en-us/sharepoint/ideal-state-configuration)
- [Notas de versión](https://learn.microsoft.com/es-es/sharepoint/sync-release-notes)
- [Salud de sincronización](https://learn.microsoft.com/sharepoint/sync-health)

Los reportes comunitarios y las hipótesis del caso son pistas de investigación, no defectos confirmados por Microsoft.

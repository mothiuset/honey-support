import { useEffect, useState } from 'react'
import {
  cancelRun,
  exportDiagnostic,
  stopRun,
  closeTool,
  loadSupportHistory,
  openRun,
  selectSupportHistory,
  selectSupportRun,
  useAppDispatch,
  useAppSelector,
} from '@/presentation/store'
import { useRoute } from '@/presentation/shared/navigation'

/** Lo que se ejecutó (en HoneySupport-datos\acciones) y, si la ruta lo pide, una ejecución abierta. */
export function useSupportHistory() {
  const dispatch = useAppDispatch()
  const route = useRoute()
  const runId = route.params.get('run')
  const history = useAppSelector(selectSupportHistory)
  const run = useAppSelector(selectSupportRun)
  const [diagnostic, setDiagnostic] = useState<{
    runId: string
    text: string
    path: string | null
    folder: string | null
  } | null>(null)

  useEffect(() => {
    void dispatch(loadSupportHistory())
  }, [dispatch, route.visit])

  useEffect(() => {
    if (runId) void dispatch(openRun(runId))
    return () => {
      void dispatch(closeTool())
    }
  }, [dispatch, runId])

  return {
    history,
    runId,
    run: run && run.id === runId ? run : null,
    cancel: (id: string) => void dispatch(cancelRun(id)),
    stop: (id: string) => void dispatch(stopRun(id)),
    diagnostic: diagnostic && diagnostic.runId === runId ? diagnostic : null,
    exportDiagnostic: async (id: string) => {
      try {
        const saved = await dispatch(exportDiagnostic(id)).unwrap()
        setDiagnostic({
          runId: id,
          text: saved.path.split(/[\\/]/).at(-1) ?? saved.path,
          path: saved.path,
          folder: saved.folder,
        })
      } catch {
        setDiagnostic({
          runId: id,
          text: 'No se pudo guardar el diagnóstico. Revise que la carpeta de datos permita escribir.',
          path: null,
          folder: null,
        })
      }
    },
  }
}

import { useEffect, useMemo, useState } from 'react'
import type { Run } from '@/application'
import {
  loadSupportHistory,
  selectActionPanel,
  selectActionToasts,
  selectSupportHistory,
  selectSupportRun,
  useAppDispatch,
  useAppSelector,
} from '@/presentation/store'

const POLL_MS = 2000

/**
 * Centro de actividad: lo que corre y lo último que terminó. Se consulta cada 2 s solo con el panel
 * abierto o con algo en curso; el resto del tiempo no hay sondeo.
 */
export function useActivity() {
  const dispatch = useAppDispatch()
  const history = useAppSelector(selectSupportHistory)
  // Lo que la pantalla ya sigue (herramienta abierta, panel lateral, avisos) se ve al instante,
  // sin esperar a la próxima lectura del historial.
  const current = useAppSelector(selectSupportRun)
  const panel = useAppSelector(selectActionPanel)
  const toasts = useAppSelector(selectActionToasts)
  const [open, setOpen] = useState(false)

  const runs = useMemo(() => {
    const live = [current, panel?.run, ...toasts.map((toast) => toast.run)]
    const byId = new Map<string, Run>()
    for (const run of history ?? []) byId.set(run.id, run)
    for (const run of live) if (run) byId.set(run.id, run)
    const all = [...byId.values()].sort((a, b) =>
      b.startedAt.localeCompare(a.startedAt),
    )
    const running = all.filter((run) => run.status === 'running')
    const rest = all.filter((run) => run.status !== 'running').slice(0, 8)
    return [...running, ...rest]
  }, [history, current, panel, toasts])
  const running = runs.filter((run) => run.status === 'running').length

  useEffect(() => {
    if (!history) void dispatch(loadSupportHistory())
  }, [dispatch, history])

  useEffect(() => {
    if (!open && running === 0) return
    if (open) void dispatch(loadSupportHistory())
    const timer = window.setInterval(() => {
      void dispatch(loadSupportHistory())
    }, POLL_MS)
    return () => {
      window.clearInterval(timer)
    }
  }, [dispatch, open, running])

  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('keydown', onKey)
    }
  }, [open])

  return {
    open,
    toggle: () => {
      setOpen((value) => !value)
    },
    close: () => {
      setOpen(false)
    },
    runs,
    running,
  }
}

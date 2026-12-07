import { useEffect, useRef, useState } from 'react'
import type {
  InstallerCandidate,
  ProcedurePreview,
  StepKind,
} from '@/application'
import {
  loadInstallers,
  previewProcedure,
  useAppDispatch,
} from '@/presentation/store'

export interface DraftStep {
  id: string
  kind: StepKind
  title: string
  params: Record<string, unknown>
  optional?: boolean
  help?: string | null
}

export interface Draft {
  slug: string
  name: string
  description: string
  steps: DraftStep[]
}

const PREVIEW_DELAY_MS = 500

function parse(text: string): Draft | null {
  try {
    const value: unknown = JSON.parse(text)
    if (
      value &&
      typeof value === 'object' &&
      Array.isArray((value as { steps?: unknown }).steps)
    )
      return value as Draft
  } catch {
    return null
  }
  return null
}

function uniqueId(base: string, steps: readonly DraftStep[]): string {
  const clean =
    base
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 36) || 'paso'
  const taken = new Set(steps.map((step) => step.id))
  if (!taken.has(clean)) return clean
  for (let n = 2; ; n += 1)
    if (!taken.has(`${clean}-${String(n)}`)) return `${clean}-${String(n)}`
}

/**
 * El editor de procesos: el formulario y el JSON editan el mismo texto, así que pasar de uno a otro
 * nunca pierde nada. El servidor revisa el borrador sin guardarlo (errores por campo, pasos con su
 * comando y lo que los impediría) medio segundo después del último cambio.
 */
export function useProcedureEditor(
  text: string,
  setText: (value: string) => void,
) {
  const dispatch = useAppDispatch()
  const [mode, setMode] = useState<'visual' | 'json'>('visual')
  const [preview, setPreview] = useState<ProcedurePreview | null>(null)
  const [installers, setInstallers] = useState<
    readonly InstallerCandidate[] | null
  >(null)
  const latest = useRef(0)
  const draft = parse(text)

  useEffect(() => {
    void dispatch(loadInstallers())
      .unwrap()
      .then(setInstallers)
      .catch(() => {
        setInstallers([])
      })
  }, [dispatch])

  useEffect(() => {
    let document: unknown
    try {
      document = JSON.parse(text)
    } catch {
      setPreview(null)
      return
    }
    const ticket = ++latest.current
    const timer = window.setTimeout(() => {
      void dispatch(previewProcedure(document))
        .unwrap()
        .then((found) => {
          if (ticket === latest.current) setPreview(found)
        })
        .catch(() => {
          if (ticket === latest.current) setPreview(null)
        })
    }, PREVIEW_DELAY_MS)
    return () => {
      window.clearTimeout(timer)
    }
  }, [dispatch, text])

  const update = (next: Draft) => {
    setText(JSON.stringify(next, null, 2))
  }

  const changeStep = (index: number, patch: Partial<DraftStep>) => {
    if (!draft) return
    update({
      ...draft,
      steps: draft.steps.map((step, i) =>
        i === index ? { ...step, ...patch } : step,
      ),
    })
  }

  const errorsFor = (field: string): string[] =>
    (preview?.errors ?? [])
      .filter((error) => error.field === field)
      .map((error) => error.message)

  return {
    mode,
    // Al formulario solo se vuelve con un JSON que se pueda leer.
    canUseVisual: draft !== null,
    showVisual: () => {
      if (draft) setMode('visual')
    },
    showJson: () => {
      setMode('json')
    },
    draft,
    preview,
    installers,
    errorsFor,
    setField: (field: 'name' | 'slug' | 'description', value: string) => {
      if (draft) update({ ...draft, [field]: value })
    },
    changeStep,
    setParam: (index: number, key: string, value: string) => {
      if (!draft) return
      // Un campo vacío desaparece del paso: el servidor aplica su valor por omisión.
      const params = Object.fromEntries(
        Object.entries(draft.steps[index]?.params ?? {}).filter(
          ([name]) => name !== key,
        ),
      )
      changeStep(
        index,
        value === '' ? { params } : { params: { ...params, [key]: value } },
      )
    },
    move: (index: number, offset: -1 | 1) => {
      if (!draft) return
      const target = index + offset
      if (target < 0 || target >= draft.steps.length) return
      const steps = [...draft.steps]
      const [moved] = steps.splice(index, 1)
      if (moved) steps.splice(target, 0, moved)
      update({ ...draft, steps })
    },
    remove: (index: number) => {
      if (!draft || draft.steps.length <= 1) return
      update({ ...draft, steps: draft.steps.filter((_, i) => i !== index) })
    },
    add: (kind: StepKind) => {
      if (!draft) return
      const step: DraftStep = {
        id: uniqueId(kind === 'manual' ? 'revisar' : kind, draft.steps),
        kind,
        title: 'Paso nuevo',
        params: {},
      }
      update({ ...draft, steps: [...draft.steps, step] })
    },
    addInstaller: (candidate: InstallerCandidate) => {
      if (!draft) return
      const step = JSON.parse(candidate.step) as DraftStep
      update({
        ...draft,
        steps: [
          ...draft.steps,
          { ...step, id: uniqueId(step.id, draft.steps) },
        ],
      })
    },
  }
}

export type ProcedureEditorView = ReturnType<typeof useProcedureEditor>

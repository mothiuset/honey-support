import { useState } from 'react'
import type { StepKind } from '@/application'
import { Button, Toolbar } from '@/presentation/shared/components'
import { CheckList } from '../../components/CheckList/CheckList'
import {
  useProcedureEditor,
  type DraftStep,
  type ProcedureEditorView,
} from '../../hooks/useProcedureEditor'
import styles from './ProcedureEditor.module.css'

export const STEP_KINDS: readonly [StepKind, string][] = [
  ['install', 'Instalar desde la carpeta de instaladores'],
  ['verify_program', 'Comprobar un programa instalado'],
  ['verify_certificate', 'Comprobar un certificado personal'],
  ['verify_service', 'Comprobar un servicio'],
  ['verify_file', 'Comprobar que existe un archivo o carpeta'],
  ['tool', 'Ejecutar una herramienta de soporte'],
  ['command', 'Ejecutar un programa con ruta completa'],
  ['manual', 'Paso que hace y marca el técnico'],
  ['reboot', 'Reiniciar: lo confirma el técnico'],
]

interface ParamField {
  readonly key: string
  readonly label: string
  readonly options?: readonly [string, string][]
}

const PARAMS: Readonly<Record<StepKind, readonly ParamField[]>> = {
  install: [
    { key: 'file', label: 'Archivo (dentro de instaladores)' },
    { key: 'args', label: 'Argumentos' },
    { key: 'entry', label: 'Instalador dentro del paquete' },
    { key: 'sha256', label: 'SHA-256 esperado' },
    {
      key: 'if_installed',
      label: 'Si ya está instalado',
      options: [
        ['', 'Instalar igual'],
        ['skip', 'Omitir el paso'],
        ['update', 'Omitir si ya tiene la versión mínima'],
      ],
    },
    { key: 'detect', label: 'Nombre instalado (para detectarlo)' },
    { key: 'min_version', label: 'Versión mínima' },
  ],
  verify_program: [
    { key: 'name', label: 'Nombre del programa' },
    { key: 'min_version', label: 'Versión mínima' },
  ],
  verify_certificate: [{ key: 'text', label: 'Texto del sujeto o emisor' }],
  verify_service: [
    { key: 'name', label: 'Nombre del servicio' },
    {
      key: 'state',
      label: 'Estado esperado',
      options: [
        ['', 'En ejecución'],
        ['Stopped', 'Detenido'],
      ],
    },
  ],
  verify_file: [{ key: 'path', label: 'Ruta completa' }],
  tool: [{ key: 'tool', label: 'Herramienta (identificador)' }],
  command: [{ key: 'command', label: 'Comando con ruta completa' }],
  manual: [],
  reboot: [],
}

function Errors({ messages }: { messages: readonly string[] }) {
  if (!messages.length) return null
  return (
    <span className={styles.error} role="alert">
      {messages.join('; ')}
    </span>
  )
}

function Input({
  label,
  value,
  errors = [],
  onChange,
  mono = false,
}: {
  label: string
  value: string
  errors?: readonly string[]
  onChange: (value: string) => void
  mono?: boolean
}) {
  return (
    <label className={styles.field}>
      <span className={styles.label}>{label}</span>
      <input
        type="text"
        aria-label={label}
        className={mono ? styles.mono : undefined}
        value={value}
        aria-invalid={errors.length > 0}
        onChange={(event) => {
          onChange(event.target.value)
        }}
      />
      <Errors messages={errors} />
    </label>
  )
}

function StepRow({
  step,
  index,
  total,
  editor,
}: {
  step: DraftStep
  index: number
  total: number
  editor: ProcedureEditorView
}) {
  const at = `steps.${String(index)}`
  const text = (value: unknown) =>
    typeof value === 'string' || typeof value === 'number' ? String(value) : ''
  return (
    <li className={styles.step} aria-label={`Paso ${String(index + 1)}`}>
      <div className={styles.stepHead}>
        <span className={styles.number}>{index + 1}</span>
        <label className={styles.field}>
          <span className={styles.label}>Tipo</span>
          <select
            aria-label="Tipo"
            value={step.kind}
            onChange={(event) => {
              editor.changeStep(index, { kind: event.target.value as StepKind })
            }}
          >
            {STEP_KINDS.map(([kind, label]) => (
              <option key={kind} value={kind}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <Toolbar align="center">
          <Button
            size="small"
            tone="ghost"
            disabled={index === 0}
            onClick={() => {
              editor.move(index, -1)
            }}
          >
            Subir
          </Button>
          <Button
            size="small"
            tone="ghost"
            disabled={index === total - 1}
            onClick={() => {
              editor.move(index, 1)
            }}
          >
            Bajar
          </Button>
          <Button
            size="small"
            tone="ghost"
            disabled={total <= 1}
            onClick={() => {
              editor.remove(index)
            }}
          >
            Quitar
          </Button>
        </Toolbar>
      </div>
      <div className={styles.grid}>
        <Input
          label="Título"
          value={step.title}
          errors={editor.errorsFor(`${at}.title`)}
          onChange={(value) => {
            editor.changeStep(index, { title: value })
          }}
        />
        <Input
          label="Identificador"
          value={step.id}
          mono
          errors={editor.errorsFor(`${at}.id`)}
          onChange={(value) => {
            editor.changeStep(index, { id: value })
          }}
        />
        {PARAMS[step.kind].map((field) =>
          field.options ? (
            <label key={field.key} className={styles.field}>
              <span className={styles.label}>{field.label}</span>
              <select
                aria-label={field.label}
                value={text(step.params[field.key])}
                onChange={(event) => {
                  editor.setParam(index, field.key, event.target.value)
                }}
              >
                {field.options.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <Input
              key={field.key}
              label={field.label}
              value={text(step.params[field.key])}
              mono={field.key !== 'name' && field.key !== 'text'}
              errors={editor.errorsFor(`${at}.params.${field.key}`)}
              onChange={(value) => {
                editor.setParam(index, field.key, value)
              }}
            />
          ),
        )}
        <Input
          label="Ayuda para el técnico"
          value={step.help ?? ''}
          onChange={(value) => {
            editor.changeStep(index, { help: value || null })
          }}
        />
      </div>
      <label className={styles.check}>
        <input
          type="checkbox"
          checked={step.optional ?? false}
          onChange={(event) => {
            editor.changeStep(index, { optional: event.target.checked })
          }}
        />
        Opcional: si falla, el proceso sigue
      </label>
      <Errors messages={editor.errorsFor(at)} />
    </li>
  )
}

function Visual({ editor }: { editor: ProcedureEditorView }) {
  const [kind, setKind] = useState<StepKind>('install')
  const [candidate, setCandidate] = useState('')
  const draft = editor.draft
  if (!draft) return null
  const chosen = editor.installers?.find((item) => item.key === candidate)
  return (
    <>
      <div className={styles.grid}>
        <Input
          label="Nombre"
          value={draft.name}
          errors={editor.errorsFor('name')}
          onChange={(value) => {
            editor.setField('name', value)
          }}
        />
        <Input
          label="Identificador"
          value={draft.slug}
          mono
          errors={editor.errorsFor('slug')}
          onChange={(value) => {
            editor.setField('slug', value)
          }}
        />
        <Input
          label="Qué deja listo"
          value={draft.description}
          onChange={(value) => {
            editor.setField('description', value)
          }}
        />
      </div>
      <h3 className={styles.subhead}>Pasos</h3>
      <Errors messages={editor.errorsFor('steps')} />
      <ol className={styles.steps}>
        {draft.steps.map((step, index) => (
          <StepRow
            key={`${String(index)}-${step.kind}`}
            step={step}
            index={index}
            total={draft.steps.length}
            editor={editor}
          />
        ))}
      </ol>
      <div className={styles.adders}>
        <label className={styles.field}>
          <span className={styles.label}>Paso nuevo</span>
          <select
            aria-label="Paso nuevo"
            value={kind}
            onChange={(event) => {
              setKind(event.target.value as StepKind)
            }}
          >
            {STEP_KINDS.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <Button
          size="small"
          onClick={() => {
            editor.add(kind)
          }}
        >
          Agregar paso
        </Button>
        <label className={styles.field}>
          <span className={styles.label}>Desde la carpeta de instaladores</span>
          <select
            aria-label="Desde la carpeta de instaladores"
            value={candidate}
            disabled={!editor.installers?.length}
            onChange={(event) => {
              setCandidate(event.target.value)
            }}
          >
            <option value="">
              {editor.installers === null
                ? 'Buscando instaladores'
                : editor.installers.length
                  ? 'Elija un instalador'
                  : 'No hay instaladores en la carpeta'}
            </option>
            {editor.installers?.map((item) => (
              <option key={item.key} value={item.key}>
                {item.file}
                {item.tech ? ` (${item.tech})` : ''}
              </option>
            ))}
          </select>
        </label>
        <Button
          size="small"
          disabled={!chosen}
          onClick={() => {
            if (chosen) editor.addInstaller(chosen)
            setCandidate('')
          }}
        >
          Agregar instalador
        </Button>
      </div>
      {chosen?.note ? <p className={styles.note}>{chosen.note}</p> : null}
    </>
  )
}

function Preview({ editor }: { editor: ProcedureEditorView }) {
  const preview = editor.preview
  if (!preview) return null
  if (preview.errors.length)
    return (
      <section className={styles.preview} aria-label="Revisión del borrador">
        <h3 className={styles.subhead}>Hay que corregir</h3>
        <ul className={styles.errors}>
          {preview.errors.map((error) => (
            <li key={`${error.field}-${error.message}`}>
              <code>{error.field || 'proceso'}</code>: {error.message}
            </li>
          ))}
        </ul>
      </section>
    )
  return (
    <section className={styles.preview} aria-label="Revisión del borrador">
      <h3 className={styles.subhead}>Así se ejecutaría</h3>
      <ol className={styles.plan}>
        {preview.steps.map((step, index) => (
          <li key={`${String(index)}-${step.title}`}>
            {step.title}
            {step.command ? (
              <code className={styles.command} title={step.command}>
                {step.command}
              </code>
            ) : null}
            {step.detail ? (
              <span className={styles.note}> {step.detail}</span>
            ) : null}
          </li>
        ))}
      </ol>
      {preview.checks.length ? <CheckList checks={preview.checks} /> : null}
    </section>
  )
}

/**
 * Editor de un proceso: formulario por pasos (subir, bajar, quitar, agregar desde la carpeta de
 * instaladores) o JSON, sobre el mismo texto. Debajo, la revisión que haría el servidor.
 */
export function ProcedureEditor({
  text,
  setText,
  onSave,
  onCancel,
}: {
  text: string
  setText: (value: string) => void
  onSave: () => void
  onCancel: () => void
}) {
  const editor = useProcedureEditor(text, setText)
  const visual = editor.mode === 'visual' && editor.canUseVisual
  return (
    <section className={styles.editor} aria-labelledby="editor-title">
      <div className={styles.top}>
        <h2 id="editor-title">Editar proceso</h2>
        <div className={styles.tabs} role="group" aria-label="Forma de editar">
          <Button
            size="small"
            tone={visual ? 'primary' : 'ghost'}
            aria-pressed={visual}
            disabled={!editor.canUseVisual}
            title={
              editor.canUseVisual
                ? undefined
                : 'Corrija el JSON para volver al formulario'
            }
            onClick={editor.showVisual}
          >
            Formulario
          </Button>
          <Button
            size="small"
            tone={visual ? 'ghost' : 'primary'}
            aria-pressed={!visual}
            onClick={editor.showJson}
          >
            Editar como JSON
          </Button>
        </div>
      </div>
      <p className={styles.note}>
        Se guarda como versión nueva; las anteriores se conservan.
      </p>
      {visual ? (
        <Visual editor={editor} />
      ) : (
        <>
          {!editor.canUseVisual ? (
            <p className={styles.error} role="alert">
              El JSON no se puede leer: revise comas, comillas y llaves.
            </p>
          ) : null}
          <textarea
            className={styles.json}
            aria-label="Definición del proceso en JSON"
            spellCheck={false}
            rows={22}
            value={text}
            onChange={(event) => {
              setText(event.target.value)
            }}
          />
        </>
      )}
      <Preview editor={editor} />
      <Toolbar align="center">
        <Button tone="primary" onClick={onSave}>
          Guardar versión
        </Button>
        <Button tone="ghost" onClick={onCancel}>
          Cancelar
        </Button>
      </Toolbar>
    </section>
  )
}

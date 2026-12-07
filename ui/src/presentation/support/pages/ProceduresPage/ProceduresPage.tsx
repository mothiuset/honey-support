import type { Procedure, ProcedureRun } from '@/application'
import {
  Button,
  DataTable,
  Lede,
  LinkButton,
  Notice,
  Tag,
  type TagTone,
  Toolbar,
  type Column,
} from '@/presentation/shared/components'
import { formatDate } from '@/presentation/shared/formatters'
import { toolHref } from '../../formatters/supportRoutes'
import { useProcedures } from '../../hooks/useProcedures'
import { ProcedureEditor } from './ProcedureEditor'
import styles from './ProceduresPage.module.css'

const RUN_STATUS: Readonly<
  Record<NonNullable<ProcedureRun['status']>, readonly [TagTone, string]>
> = {
  pending: ['honey', 'Sin terminar'],
  waiting: ['honey', 'Espera al técnico'],
  reboot_pending: ['honey', 'Falta reiniciar'],
  failed: ['bad', 'Detenido por un fallo'],
  cancelled: ['neutral', 'Cancelado'],
  finished_with_skips: ['honey', 'Terminado con omitidos'],
  finished: ['ok', 'Terminado'],
}

function runStatusTag(run: ProcedureRun): readonly [TagTone, string] {
  if (run.status) return RUN_STATUS[run.status]
  if (run.finished) return RUN_STATUS.finished
  return run.steps.some((s) => s.state === 'failed')
    ? RUN_STATUS.failed
    : RUN_STATUS.pending
}

const runColumns: readonly Column<ProcedureRun>[] = [
  { key: 'name', label: 'Proceso', sortable: true, value: (run) => run.name },
  {
    key: 'progress',
    label: 'Avance',
    value: (run) =>
      `${String(run.steps.filter((s) => s.state === 'ok' || s.state === 'skipped').length)} de ${String(run.steps.length)}`,
  },
  {
    key: 'state',
    label: 'Estado',
    render: (run) => {
      const [tone, label] = runStatusTag(run)
      return <Tag tone={tone}>{label}</Tag>
    },
  },
  {
    key: 'updated',
    label: 'Última actividad',
    priority: 2,
    sortable: true,
    value: (run) => run.updatedAt,
    render: (run) => formatDate(run.updatedAt),
  },
  {
    key: 'device',
    label: 'Equipo',
    priority: 3,
    value: (run) => run.device ?? '',
  },
  {
    key: 'continue',
    label: 'Acción',
    render: (run) =>
      run.finished ? null : (
        <LinkButton
          size="small"
          href={toolHref('procedure.run', { run: run.id })}
        >
          Continuar
        </LinkButton>
      ),
  },
]

function ProcedureCard({
  procedure,
  onEdit,
  onRemove,
}: {
  procedure: Procedure
  onEdit: () => void
  onRemove: () => void
}) {
  return (
    <li className={styles.card} data-procedure={procedure.slug}>
      <div className={styles.head}>
        <h3>{procedure.name}</h3>
        {procedure.template ? (
          <Tag>Plantilla incluida</Tag>
        ) : (
          <Tag tone="honey">Versión {procedure.version}</Tag>
        )}
      </div>
      {procedure.description ? (
        <p className={styles.description}>{procedure.description}</p>
      ) : null}
      <details>
        <summary>{procedure.steps.length} pasos</summary>
        <ol className={styles.steps}>
          {procedure.steps.map((step) => (
            <li key={step.id}>
              {step.title}
              {step.optional ? (
                <span className={styles.muted}> (opcional)</span>
              ) : null}
            </li>
          ))}
        </ol>
      </details>
      <Toolbar align="center">
        <LinkButton
          tone="primary"
          size="small"
          href={toolHref('procedure.run', { procedure: procedure.slug })}
        >
          Ejecutar
        </LinkButton>
        <Button size="small" onClick={onEdit}>
          {procedure.template ? 'Personalizar' : 'Editar'}
        </Button>
        {procedure.template ? null : (
          <Button size="small" tone="ghost" onClick={onRemove}>
            Eliminar
          </Button>
        )}
      </Toolbar>
    </li>
  )
}

export function ProceduresPage() {
  const view = useProcedures()

  return (
    <>
      <h1>Procesos de instalación</h1>
      <Lede>
        Listas de pasos para dejar un equipo listo. Honey Support hace los pasos
        automáticos, se detiene en los manuales hasta que usted los marque y se
        puede continuar después, incluso tras reiniciar. Los instaladores se
        toman de HoneySupport-datos\instaladores.
      </Lede>
      {view.message ? (
        <Notice>
          <p>{view.message}</p>
        </Notice>
      ) : null}

      {view.editing !== null ? (
        <ProcedureEditor
          text={view.editing}
          setText={view.setEditing}
          onSave={() => void view.save()}
          onCancel={() => {
            view.setEditing(null)
          }}
        />
      ) : (
        <Toolbar align="center">
          <Button onClick={view.create}>Nuevo proceso</Button>
        </Toolbar>
      )}

      <h2>Procesos</h2>
      {view.procedures === null ? (
        <Lede live>Cargando.</Lede>
      ) : (
        <ul className={styles.list}>
          {view.procedures.map((procedure) => (
            <ProcedureCard
              key={procedure.slug}
              procedure={procedure}
              onEdit={() => {
                view.edit(procedure)
              }}
              onRemove={() => {
                view.remove(procedure)
              }}
            />
          ))}
        </ul>
      )}

      <h2>Ejecuciones recientes</h2>
      <DataTable
        columns={runColumns}
        rows={view.runs ?? []}
        rowKey={(run) => run.id}
        loading={view.runs === null}
        emptyText="Todavía no se ejecutó ningún proceso."
      />
    </>
  )
}

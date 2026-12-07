import type { Run } from '@/application'
import { Button, Tag } from '@/presentation/shared/components'
import { formatDate } from '@/presentation/shared/formatters'
import { RouteLink } from '@/presentation/shared/navigation'
import { runHref } from '../../formatters/supportRoutes'
import { duration, RUN_STATES } from '../../formatters/supportText'
import { useActivity } from '../../hooks/useActivity'
import styles from './ActivityCenter.module.css'

function elapsed(run: Run): string {
  if (run.finishedAt) return duration(run.startedAt, run.finishedAt)
  return duration(run.startedAt, new Date().toISOString())
}

function Item({ run, onOpen }: { run: Run; onOpen: () => void }) {
  const state = RUN_STATES[run.status]
  const running = run.status === 'running'
  const { done, total, label } = run.progress
  const last = run.log.at(-1)?.text
  return (
    <li className={styles.item}>
      <div className={styles.head}>
        <strong className={styles.title} title={run.title}>
          {run.title}
        </strong>
        <Tag tone={state.tone}>
          {run.stopRequested && running ? 'Se detendrá' : state.label}
        </Tag>
      </div>
      {running ? (
        <div className={styles.progress}>
          {total > 0 ? (
            <progress max={total} value={done} aria-label={run.title} />
          ) : (
            <progress aria-label={run.title} />
          )}
          {label ? <span className={styles.step}>{label}</span> : null}
        </div>
      ) : null}
      <p className={styles.meta}>
        {formatDate(run.startedAt)} · {elapsed(run)}
      </p>
      {last ? (
        <p className={styles.last} title={last}>
          {last}
        </p>
      ) : null}
      <RouteLink href={runHref(run.id)} onClick={onOpen}>
        Ver detalle
      </RouteLink>
    </li>
  )
}

/**
 * Centro de actividad: un botón en la barra de estado con cuántas acciones corren y un panel no
 * modal con el paso actual, la duración y la última línea del registro de cada una.
 */
export function ActivityCenter() {
  const activity = useActivity()
  return (
    <>
      <button
        type="button"
        className={styles.toggle}
        aria-expanded={activity.open}
        aria-controls="activity-center"
        onClick={activity.toggle}
      >
        {activity.running > 0 ? (
          <>
            <span className={styles.pulse} aria-hidden="true" />
            {String(activity.running)}{' '}
            <span className={styles.wide}>
              {activity.running === 1 ? 'acción' : 'acciones'}
            </span>{' '}
            en curso
          </>
        ) : (
          'Actividad'
        )}
      </button>
      {activity.open ? (
        <section
          id="activity-center"
          className={styles.panel}
          aria-label="Centro de actividad"
        >
          <div className={styles.bar}>
            <h2 className={styles.heading}>Actividad</h2>
            <Button size="small" tone="ghost" onClick={activity.close}>
              Cerrar
            </Button>
          </div>
          {activity.runs.length ? (
            <ul className={styles.list}>
              {activity.runs.map((run) => (
                <Item key={run.id} run={run} onOpen={activity.close} />
              ))}
            </ul>
          ) : (
            <p className={styles.empty}>
              Todavía no se ejecutó ninguna acción.
            </p>
          )}
        </section>
      ) : null}
    </>
  )
}

// Comparación de dos versiones, del mismo equipo o contra la referencia de un equipo sano.

import type { Comparison } from '@/domain/comparison/Comparison'
import type { HoneySupportGateway } from '../../ports/HoneySupportGateway'

export interface ComparisonUseCases {
  compare(baseId: string, targetId: string): Promise<Comparison>
}

export function createComparisonUseCases({
  gateway,
}: {
  gateway: HoneySupportGateway
}): ComparisonUseCases {
  return { compare: (baseId, targetId) => gateway.compare(baseId, targetId) }
}

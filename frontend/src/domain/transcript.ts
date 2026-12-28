import type { Segment } from './types'

/** Same value as Orchestrator.low_confidence_threshold. */
export const LOW_CONFIDENCE = 0.6

export const isLowConfidence = (s: Segment) => s.confidence !== undefined && s.confidence < LOW_CONFIDENCE

/** Demo review rule: an unconfirmed low-confidence line, or a line with no known speaker. */
export const needsReview = (s: Segment) => (isLowConfidence(s) && !s.corrected) || (s.speaker ?? 'unknown') === 'unknown'

export const segmentLabel = (id: number) => `Seg-${String(id).padStart(3, '0')}`

export const clock = (seconds: number) =>
  `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`

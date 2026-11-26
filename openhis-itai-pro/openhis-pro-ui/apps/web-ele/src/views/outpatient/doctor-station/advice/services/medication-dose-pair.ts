/** Update both dose fields in one patch; clearing either side clears the pair. */
export function medicationDosePairPatch(
  item: { doseBandConvertK?: number; doseConvertRatio?: number },
  side: 'split' | 'dose',
  value: number | undefined,
) {
  const empty = { singleDose: undefined, doseConvertRatio: undefined, dosePresetKind: undefined };
  if (value === undefined || !Number.isFinite(value) || value <= 0) return empty;
  const k = item.doseBandConvertK;
  if (k === undefined || !Number.isFinite(k) || k <= 0) {
    return { ...empty, ...(side === 'split' ? { singleDose: value } : { doseConvertRatio: value }) };
  }
  const splitRound = (n: number) => Math.round(n * 100) / 100;
  const doseRound = (n: number) => Math.round(n * 1_000_000) / 1_000_000;
  if (side === 'dose') {
    return { singleDose: splitRound(value / k), doseConvertRatio: value, dosePresetKind: undefined };
  }
  const previousDose = item.doseConvertRatio;
  // Preserve the exact dose when the left value is only its rounded representation.
  const preserve = previousDose !== undefined && Number.isFinite(previousDose) && previousDose > 0 &&
    splitRound(value) === splitRound(previousDose / k);
  return { singleDose: value, doseConvertRatio: preserve ? previousDose : doseRound(value * k), dosePresetKind: undefined };
}

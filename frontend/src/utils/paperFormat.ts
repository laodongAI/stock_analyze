/** Shared formatting for paper trading workspaces. */
export function formatPaperNumber(value: unknown, digits = 2): string {
  if (value == null || value === "") return "-";
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(digits) : "-";
}

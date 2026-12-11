export interface ValidationDiagnostic {
  loc: unknown[];
  msg: string;
}

export function readValidationDiagnostics(value: unknown): ValidationDiagnostic[] | null {
  if (!Array.isArray(value) || value.length === 0) return null;
  const diagnostics: ValidationDiagnostic[] = [];
  for (const entry of value) {
    if (typeof entry !== 'object' || entry === null || typeof entry.msg !== 'string') return null;
    diagnostics.push({ loc: Array.isArray(entry.loc) ? entry.loc : [], msg: entry.msg });
  }
  return diagnostics;
}

export function validationDiagnostics(problem: { type?: unknown; detail?: unknown; errors?: unknown }): {
  entries: ValidationDiagnostic[] | null;
  fromExtension: boolean;
} {
  const fromExtension = problem.type === 'urn:blizzard:problem:config-field-invalid';
  return { entries: readValidationDiagnostics(fromExtension ? problem.errors : problem.detail), fromExtension };
}

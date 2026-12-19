// Browser storage is origin-local. Account and workspace are separate tuple fields,
// not concatenated user-provided names, so prefixes cannot match another account.
export function layoutKey(principal: string, id: string) {
  return `studio.layout.1:${JSON.stringify([principal, id])}`
}

const prefix = 'studio.canvas.1:'
export function canvasKey(principal: string, id: string, instance: string | null | undefined, branch: string, scope: string) {
  return prefix + JSON.stringify([principal, id, instance, branch, scope])
}

export function clearStudioSession(principal: string, id?: string) {
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (!key.startsWith(prefix)) continue
      let parts: unknown
      try { parts = JSON.parse(key.slice(prefix.length)) } catch { continue }
      if (Array.isArray(parts) && parts[0] === principal && (id === undefined || parts[1] === id)) {
        sessionStorage.removeItem(key)
      }
    }
    if (id !== undefined) localStorage.removeItem(layoutKey(principal, id))
  } catch { /* Storage may be disabled by browser policy. */ }
}

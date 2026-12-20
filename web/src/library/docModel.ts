// Lossless visual editing helpers for meanwhile.blueprint/2 JSON/YAML documents.
// Allows non-programmer authors to visually edit packs that do not have a .mw sidecar
// (such as legacy or YAML-imported story packs) without losing any fields or expressions.

export type BlueprintDoc = Record<string, unknown>

export interface DocFieldDef {
  type: string
  default?: unknown
  min?: number
  max?: number
  [key: string]: unknown
}

export interface DocComponentDef {
  target: 'node' | 'edge'
  requires?: string[]
  fields?: Record<string, DocFieldDef>
  [key: string]: unknown
}

export interface DocPlace {
  bind: string
  id: string
  name: string
  key: string
  hasPlaceComp: boolean
}

export interface DocRoute {
  bind: string
  id: string
  from: string
  to: string
  open: boolean
  bidirectional: boolean
}

export interface DocEntity {
  bind: string
  id: string
  label: string
  components: Record<string, Record<string, unknown>>
}

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

export function cloneDoc<T extends BlueprintDoc>(doc: T): T {
  return JSON.parse(JSON.stringify(doc)) as T
}

export function decodeDocLiteral(raw: unknown): string {
  if (typeof raw === 'boolean' || typeof raw === 'number') return String(raw)
  if (typeof raw !== 'string') return ''
  const trimmed = raw.trim()
  if (trimmed.length >= 2 && trimmed.startsWith('"') && trimmed.endsWith('"')) {
    try { return String(JSON.parse(trimmed)) } catch { return trimmed.slice(1, -1) }
  }
  return trimmed
}

export function encodeDocString(value: string): string {
  return JSON.stringify(value)
}

export function getDocMeta(doc: BlueprintDoc): { id: string; version: number; requires: Array<{ id: string; version: number }> } {
  const pack = asRecord(doc.pack)
  const reqs = Array.isArray(doc.requires) ? doc.requires : []
  return {
    id: typeof pack.id === 'string' ? pack.id : '',
    version: typeof pack.version === 'number' ? pack.version : 1,
    requires: reqs
      .map(item => asRecord(item))
      .filter(r => typeof r.id === 'string' && typeof r.version === 'number')
      .map(r => ({ id: r.id as string, version: r.version as number })),
  }
}

export function getDocGuide(doc: BlueprintDoc): { title: string; role: string; rules: string[] } {
  const guide = asRecord(doc.guide)
  return {
    title: typeof guide.title === 'string' ? guide.title : '',
    role: typeof guide.role === 'string' ? guide.role : '',
    rules: Array.isArray(guide.rules) ? guide.rules.filter((x): x is string => typeof x === 'string') : [],
  }
}

export function setDocGuide(doc: BlueprintDoc, patch: Partial<{ title: string; role: string; rules: string[] }>): BlueprintDoc {
  const next = cloneDoc(doc)
  const guide = { ...asRecord(next.guide), ...patch }
  next.guide = guide
  return next
}

export function getDocComponents(doc: BlueprintDoc): Array<[string, DocComponentDef]> {
  const comps = asRecord(doc.components)
  return Object.entries(comps).map(([name, val]) => {
    const rec = asRecord(val)
    return [name, {
      ...rec,
      target: rec.target === 'edge' ? 'edge' : 'node',
      fields: asRecord(rec.fields) as Record<string, DocFieldDef>,
    }]
  })
}

export function setDocComponent(doc: BlueprintDoc, name: string, def: DocComponentDef | null): BlueprintDoc {
  const next = cloneDoc(doc)
  const comps = { ...asRecord(next.components) }
  if (def === null) delete comps[name]
  else comps[name] = def
  next.components = comps
  return next
}

export function listInitActions(doc: BlueprintDoc): string[] {
  const actions = asRecord(doc.actions)
  return Object.entries(actions)
    .filter(([, val]) => {
      const body = asRecord(val).body
      return Array.isArray(body) && body.some(st => {
        const op = asRecord(st).op
        return op === 'create_node' || op === 'create_edge'
      })
    })
    .map(([name]) => name)
}

export function extractDocScene(doc: BlueprintDoc, actionName: string): {
  places: DocPlace[]
  routes: DocRoute[]
  entities: DocEntity[]
} {
  const action = asRecord(asRecord(doc.actions)[actionName])
  const body = Array.isArray(action.body) ? action.body : []
  const places: DocPlace[] = []
  const routes: DocRoute[] = []
  const entities: DocEntity[] = []

  for (const item of body) {
    const st = asRecord(item)
    if (st.op === 'create_node') {
      const bind = typeof st.bind === 'string' ? st.bind : ''
      const id = decodeDocLiteral(st.id)
      const comps = asRecord(st.components)
      const scene = asRecord(comps['std.spatial.Scene'])
      const place = asRecord(comps.Place)
      if (comps['std.spatial.Scene'] || comps.Place) {
        const rawName = scene.name ?? place.name ?? id
        places.push({
          bind,
          id,
          name: decodeDocLiteral(rawName) || id,
          key: decodeDocLiteral(place.key) || id,
          hasPlaceComp: Boolean(comps.Place),
        })
      } else {
        const speaker = asRecord(comps['std.narrative.Speaker'])
        const charComp = asRecord(comps.Character)
        const itemComp = asRecord(comps.Item)
        const display = decodeDocLiteral(speaker.name ?? charComp.name ?? itemComp.name ?? id) || id
        entities.push({
          bind,
          id,
          label: display,
          components: comps as Record<string, Record<string, unknown>>,
        })
      }
    } else if (st.op === 'create_edge') {
      const bind = typeof st.bind === 'string' ? st.bind : ''
      const id = decodeDocLiteral(st.id)
      const from = typeof st.from === 'string' ? st.from : ''
      const to = typeof st.to === 'string' ? st.to : ''
      const comps = asRecord(st.components)
      const passage = asRecord(comps['std.spatial.Passage'])
      const route = asRecord(comps['std.spatial.Route'])
      const openVal = decodeDocLiteral(passage.open)
      const bidirVal = decodeDocLiteral(route.bidirectional)
      routes.push({
        bind,
        id,
        from,
        to,
        open: openVal !== 'false',
        bidirectional: bidirVal !== 'false',
      })
    }
  }
  return { places, routes, entities }
}

function nextBind(body: unknown[], prefix: 'n' | 'e'): string {
  const used = new Set<string>()
  for (const st of body) {
    const bind = asRecord(st).bind
    if (typeof bind === 'string') used.add(bind)
  }
  let idx = 0
  while (used.has(`${prefix}${idx}`)) idx += 1
  return `${prefix}${idx}`
}

export function updateDocPlace(doc: BlueprintDoc, actionName: string, bind: string, newName: string): BlueprintDoc {
  const next = cloneDoc(doc)
  const action = asRecord(asRecord(next.actions)[actionName])
  const body = Array.isArray(action.body) ? action.body : []
  for (const item of body) {
    const st = asRecord(item)
    if (st.op === 'create_node' && st.bind === bind) {
      const comps = asRecord(st.components)
      if (comps['std.spatial.Scene']) {
        asRecord(comps['std.spatial.Scene']).name = encodeDocString(newName)
      }
      if (comps.Place) {
        asRecord(comps.Place).name = encodeDocString(newName)
      }
      break
    }
  }
  return next
}

export function updateDocRouteOpen(doc: BlueprintDoc, actionName: string, bind: string, open: boolean): BlueprintDoc {
  const next = cloneDoc(doc)
  const action = asRecord(asRecord(next.actions)[actionName])
  const body = Array.isArray(action.body) ? action.body : []
  for (const item of body) {
    const st = asRecord(item)
    if (st.op === 'create_edge' && st.bind === bind) {
      const comps = asRecord(st.components)
      if (!comps['std.spatial.Passage']) comps['std.spatial.Passage'] = {}
      asRecord(comps['std.spatial.Passage']).open = open ? 'true' : 'false'
      break
    }
  }
  return next
}

export function addDocPlace(doc: BlueprintDoc, actionName: string, name: string, keySlug?: string): BlueprintDoc {
  const next = cloneDoc(doc)
  const actions = asRecord(next.actions)
  const action = asRecord(actions[actionName])
  if (!Array.isArray(action.body)) action.body = []
  const body = action.body as unknown[]
  const bind = nextBind(body, 'n')
  const slug = (keySlug || `place_${bind}`).replace(/[^A-Za-z0-9_]/g, '_') || `place_${bind}`
  const hasPlace = Boolean(asRecord(next.components).Place)
  const components: Record<string, unknown> = {
    'std.spatial.Scene': { name: encodeDocString(name) },
  }
  if (hasPlace) {
    components.Place = {
      key: encodeDocString(slug),
      name: encodeDocString(name),
      details: encodeDocString(JSON.stringify({ name })),
      rank: String(body.length),
    }
  }
  body.push({
    op: 'create_node',
    bind,
    id: encodeDocString(`scene_${slug}`),
    components,
  })
  return next
}

export function removeDocNode(doc: BlueprintDoc, actionName: string, bind: string): BlueprintDoc {
  const next = cloneDoc(doc)
  const action = asRecord(asRecord(next.actions)[actionName])
  if (!Array.isArray(action.body)) return next
  action.body = (action.body as unknown[]).filter(item => {
    const st = asRecord(item)
    if (st.op === 'create_node' && st.bind === bind) return false
    if (st.op === 'create_edge' && (st.from === bind || st.to === bind)) return false
    if (st.op === 'patch' && st.target === bind) return false
    return true
  })
  return next
}

export function addDocRoute(doc: BlueprintDoc, actionName: string, from: string, to: string, open = true): BlueprintDoc {
  const next = cloneDoc(doc)
  const action = asRecord(asRecord(next.actions)[actionName])
  if (!Array.isArray(action.body)) action.body = []
  const body = action.body as unknown[]
  const bind = nextBind(body, 'e')
  body.push({
    op: 'create_edge',
    bind,
    id: encodeDocString(`route_${from}_${to}_${bind}`),
    from,
    to,
    components: {
      'std.spatial.Passage': { open: open ? 'true' : 'false' },
      'std.spatial.Route': { a: from, b: to, bidirectional: 'true' },
    },
  })
  return next
}

export function removeDocRoute(doc: BlueprintDoc, actionName: string, bind: string): BlueprintDoc {
  const next = cloneDoc(doc)
  const action = asRecord(asRecord(next.actions)[actionName])
  if (!Array.isArray(action.body)) return next
  action.body = (action.body as unknown[]).filter(item => {
    const st = asRecord(item)
    return !(st.op === 'create_edge' && st.bind === bind)
  })
  return next
}

export function updateDocEntityField(
  doc: BlueprintDoc,
  actionName: string,
  bind: string,
  compName: string,
  fieldName: string,
  rawValue: string,
  fieldType?: string,
): BlueprintDoc {
  const next = cloneDoc(doc)
  const action = asRecord(asRecord(next.actions)[actionName])
  const body = Array.isArray(action.body) ? action.body : []
  for (const item of body) {
    const st = asRecord(item)
    if (st.op === 'create_node' && st.bind === bind) {
      const comps = asRecord(st.components)
      const comp = asRecord(comps[compName])
      const t = rawValue.trim()
      if (fieldType === 'bool') {
        comp[fieldName] = t === 'true' ? 'true' : 'false'
      } else if (fieldType === 'int' || fieldType === 'float') {
        comp[fieldName] = t || '0'
      } else {
        comp[fieldName] = encodeDocString(rawValue)
      }
      break
    }
  }
  return next
}

export function forkBlueprintDoc(doc: BlueprintDoc, newId: string, newTitle?: string): BlueprintDoc {
  const next = cloneDoc(doc)
  const pack = asRecord(next.pack)
  pack.id = newId.trim()
  pack.version = 1
  next.pack = pack
  if (newTitle !== undefined && newTitle.trim()) {
    const guide = asRecord(next.guide)
    guide.title = newTitle.trim()
    next.guide = guide
  }
  return next
}

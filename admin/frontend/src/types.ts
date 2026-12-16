export type ValidationStatus = {
  valid: boolean;
  errors: string[];
};

export interface Resource {
  id: string;
  resource_id: string;
  resource_version: string;
  coexistence?: 'parallel' | 'singleton';
  type: string;
  metadata?: { name?: string; description?: string; tags?: string[] };
  extends?: string;
  data: Record<string, unknown>;
}

export interface ResourceField {
  type: 'text' | 'integer' | 'boolean' | 'texts' | 'ref' | 'refs' | 'object' | 'objects';
  required?: boolean;
  default?: unknown;
  label?: string;
  min?: number;
  max?: number;
  options?: unknown[];
  target?: string;
}

export interface ResourceSchema {
  fields: Record<string, ResourceField>;
  editor?: { title: string; fields: string[] }[];
}

// New resources have a qualified runtime id, but no UUID until the server saves them.
export type ResourceDraft = Omit<Resource, 'resource_id'> & { resource_id?: string };

export type ResourceManifest = (
  { origin: 'builtin'; namespace: null } | { origin: 'player'; namespace: string }
) & {
  raw: string;
  data: {
    format: 'meanwhile.package/2';
    package_id: string;
    name?: string;
    id: string;
    version: string;
    requires: Record<string, string>;
    dependency_ids: Record<string, string>;
    resources: Resource[];
  } | null;
};

export interface ResourceLibrary {
  public_revision?: string;
  packages: Record<string, {
    package_id: string; name?: string; version: string; requires: Record<string, string>;
    dependency_ids: Record<string, string>; digest: string;
  }>;
  manifests: Record<string, ResourceManifest>;
  resources: Record<string, Resource>;
  references: Record<string, string[]>;
  referenced_by: Record<string, string[]>;
  revision: string;
  validation: ValidationStatus;
}

export type PackageEdit = { revision: string } & (
  { raw: string } | { resource: ResourceDraft; create: boolean }
);

export type ProfileLock = { profile_id: string; lock_id: string };
export type WorkshopSite = { url: string; site_id: string };
export type WorkshopSource = { name: string; url: string; managed?: boolean; authenticated?: boolean };
export interface WorkshopProfile extends ProfileLock {
  source: string;
  registries?: Record<string, WorkshopSite>;
  peer_enabled?: boolean;
  roots: string[];
  overrides?: Record<string, string>;
  packages?: (WorkshopPackage & { source?: string })[];
  previous_lock_id: string | null;
}
export interface WorkshopProfiles {
  sources: WorkshopSource[];
  items: WorkshopProfile[];
}

type Rating = 'general' | 'teen' | 'mature';
export interface WorkshopSecurity {
  status: 'unsigned' | 'untrusted' | 'trusted' | 'blocked';
  pinned: string | null;
  signers: { issuer: string; key_id: string; authorized: boolean }[];
  reviews: {
    issuer: string; result: string; active: boolean;
    policy: { id: string; jurisdiction: string; version: string };
  }[];
  reason?: string | null;
}
export interface WorkshopRelease {
  format: string;
  package_id: string;
  version: string;
  sha256: string;
  size: number;
  provides: (Pick<Resource, 'id' | 'resource_id' | 'resource_version' | 'coexistence'> & { definition_digest: string })[];
  license: string;
  requires: Record<string, string>;
  release_digest: string;
}
type WorkshopPackage = {
  namespace: string; id: string; version: string; size: number; rating: Rating; kind?: 'package' | 'bundle';
  package_id?: string;
  release_digest?: string | null;
  security?: WorkshopSecurity;
};
export interface WorkshopSearch {
  items: (WorkshopPackage & { description: string; license: string })[];
  next_cursor: string | null;
}
export type PlanInput = { profile_id: string } & (
  { action: 'install'; source: string; roots: string[]; overrides?: Record<string, string> } | { action: 'rollback' | 'remove' }
);
export type ImportInput = { profile_id: string; document: Record<string, unknown>; mirror?: string };
export type WorkshopUpdates = { items: { current: string; latest: string }[]; roots: string[] };
export interface WorkshopPlan {
  plan_id: string;
  action: PlanInput['action'] | 'transfer';
  source: string;
  profile_id: string;
  roots: string[];
  packages: (WorkshopPackage & { source?: string; sha256: string; cached: boolean })[];
}
interface PublishFields {
  source: string;
  namespace: string;
  id: string;
  license: string;
  rating: Rating;
  description: string;
}
export type PublishInput = PublishFields & { bindings?: Record<string, string> };
export type BundleInput = PublishFields & ProfileLock & { version: string };
export interface PublishPreview {
  plan_id: string;
  release?: WorkshopRelease;
  security?: WorkshopSecurity;
  raw: string;
  requires: Record<string, { namespace: string; version: string; sha256: string }>;
  version: string;
}

export interface StoryItem {
  id: string;
  name: string;
  default_start: string;
  data: { starts: Record<string, unknown>; cast: Record<string, unknown> } | null;
  validation: ValidationStatus;
}

export interface SaveSummary {
  name: string;
  active: boolean;
  user_version?: number;
  story_id?: string;
  world_id?: string;
  origin?: string;
  active_branch?: string;
  head_node?: number;
  step?: number;
  time_label?: string;
  location?: string | null;
  node_count?: number;
  branch_count?: number;
  error?: string | null;
}

export interface SaveNodeSummary {
  id: number;
  parent_id: number | null;
  step: number;
  time_label: string;
  location: string | null;
  input: string;
  narration_preview: string;
  branches: string[];
  tags: string[];
  is_head: boolean;
}

export interface TypeEntry {
  kind: string;
  definition: Record<string, unknown>;
  dependencies: string[];
  usages: string[];
  capabilities: string[];
}

export interface TypeReflection {
  digest: string;
  entries: Record<string, TypeEntry>;
}

interface TransformOutcome {
  id: string;
  type: string;
  at: number;
  roles: Record<string, string>;
  generations: Partial<Record<string, number>>;
  params: Record<string, unknown>;
  effects: Record<string, unknown>[];
  captured: Record<string, unknown>;
}

export interface SaveNodeDetail {
  slot: string;
  active_branch: string;
  node: number;
  version: string | null;
  time_label: string;
  narration_plain: string;
  types: TypeReflection;
  panel: { owner: string; key: string; group: string; label: string; value: string; style: string; importance: string }[];
  perceptions: Record<string, any>;
  snapshot: Record<string, any> & {
    generations: Record<string, number>;
    turn: { input: string; outcomes: TransformOutcome[] };
  };
}

export interface SaveTimelinePage {
  nodes: SaveNodeSummary[];
  node_count: number;
  next_cursor: string | null;
}

export interface SaveDetail extends SaveTimelinePage {
  name: string;
  active: boolean;
  active_branch: string;
  head_node: number;
  branches: { name: string; head: number; step: number; active: boolean }[];
  tags: { name: string; node: number; step: number }[];
  head_detail: SaveNodeDetail;
}

export interface FormControl {
  encoding: 'string' | 'integer' | 'boolean' | 'array' | 'decimal';
  options: boolean;
  choices: string[];
  min?: number | null;
  max?: number | null;
  required?: boolean;
  places?: number;
  value_type?: string;
}

export interface CreationForm {
  templates: string[];
  questions: { id: string; question: string; detail: string; multiple: boolean;
    options: { label: string; value: string }[] }[];
  controls: Record<string, FormControl>;
}

export interface CastingCatalog {
  packages: Record<string, { version: string; requires: Record<string, string>; included: boolean; types: string[] }>;
  cards: Record<string, { name: string; occupation?: string | null; age_years?: number | null }>;
  slots: Record<string, { card: string; name: string; required: boolean; min_age?: number | null; max_age?: number | null }>;
  scenes: Record<string, string>;
  initial_control: string;
}

export interface CastingEntry {
  card?: string;
  pool?: string[];
  adaptation?: 'original' | 'role' | 'custom';
  name?: string;
  occupation?: string;
  scene?: string;
  relation?: string;
  arrival?: 'immediate' | 'delayed' | 'trigger' | 'natural';
  after?: number;
  trigger?: string;
  supplement?: string;
}

export interface Casting {
  packages?: string[];
  control?: string;
  replace?: Record<string, CastingEntry>;
  add?: Record<string, CastingEntry>;
  remove?: string[];
  relationships?: Record<string, string>;
  initial?: Record<string, unknown>;
}

export interface CastingPreview {
  revision?: string;
  preset_digest?: string;
  packages: Record<string, string>;
  controlled_id: string;
  cast: Record<string, {
    name: string; card: string; occupation: string | null; scene: string | null; age_years: number | null;
    arrival: Pick<CastingEntry, 'arrival' | 'after' | 'trigger'>;
  }>;
  warnings: string[];
  seed: number;
  initial?: Record<string, unknown>;
}

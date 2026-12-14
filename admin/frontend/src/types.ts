export type ValidationStatus = {
  valid: boolean;
  errors: string[];
};

export type CardKind = 'character' | 'preset';

export interface CardItem {
  id: string;
  kind: CardKind;
  name: string;
  tags: string[];
  data: Record<string, any> | null;
  raw: string;
  validation: ValidationStatus;
}

export interface WorldSubFile<T = Record<string, any>> {
  data: T | null;
  raw: string;
  exists?: boolean;
  validation: ValidationStatus;
}

export interface WorldItem {
  id: string;
  name: string;
  currency: string | null;
  world: WorldSubFile;
  lorebook: WorldSubFile<{ entries: Record<string, LoreEntry> }>;
  scenes: WorldSubFile<{ scenes?: Record<string, SceneDef>; passages?: Record<string, PassageDef> }>;
}

export interface LoreEntry {
  order: number;
  key: string[];
  constant: boolean;
  disable: boolean;
  comment: string;
  content: string;
}

export interface SceneDef {
  name: string;
  parent?: string | null;
  environment?: {
    temperature?: number | null;
    humidity?: number | null;
    lighting?: string | null;
    privacy?: string | null;
    noise?: string | null;
    noise_range?: number | null;
    smell?: string | null;
    smell_range?: number | null;
  } | null;
  facilities?: Record<string, string> | null;
  menu?: Record<string, number> | null;
  locals?: Record<string, { name: string; role: string; pose?: string | null }> | null;
}

export interface PassageDef {
  a: string;
  b: string;
  door: string;
}

export interface StoryData extends Record<string, any> {
  type_packages?: string[];
  view_packages?: string[];
  views?: Record<string, unknown>;
  starts?: Record<string, Record<string, any> & { components?: Record<string, unknown> }>;
}

export interface StoryItem {
  component_fields: Record<string, { type: string; label: string; value_type: string; options: string[];
    min: number | null; max: number | null }>;
  id: string;
  name: string;
  world: string;
  default_start: string;
  data: StoryData | null;
  raw: string;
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

export interface SaveDetail {
  name: string;
  active: boolean;
  active_branch: string;
  head_node: number;
  branches: { name: string; head: number; step: number; active: boolean }[];
  tags: { name: string; node: number; step: number }[];
  nodes: SaveNodeSummary[];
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

export interface AuthoringForms {
  controls: Record<string, FormControl>;
  modes: string[];
  default_mode: string;
  default_type: string;
  languages: string[];
  default_language: string;
  privacy: string[];
  doors: string[];
}

export interface OverviewData {
  active_slot: string | null;
  counts: {
    characters: number;
    presets: number;
    worlds: number;
    stories: number;
    saves: number;
  };
  invalid: {
    characters: string[];
    presets: string[];
    worlds: string[];
    stories: string[];
  };
  schemas: {
    forms: AuthoringForms;
    card: Record<string, any>;
    types_version: number;
  };
}

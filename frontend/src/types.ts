export type StorySecret={id:string;status:'hidden'|'known'|'spoiler';category?:'own'|'known'|'biography'|'related'|'world';knowledge_status?:string;text?:string;fact_id?:string;source?:string;reveal_id?:string;slot_id?:string;audience?:{known:string[];suspected:string[]}};
export type StoryNotice={id:string;kind:'thread_new'|'secret_new'|'secret_revealed';text:string;turn_id:number;slot_id?:string;character_ids?:string[];thread_id?:string;available?:boolean};
import type {RuntimeNotice} from './RuntimeNotifications';
export type Provider = "local" | "deepseek" | "compatible";
export type Section =
  "game" | "world" | "characters" | "memory" | "branches" | "settings";
export interface ModelConfig {
  provider: Provider;
  model: string;
  context_length: number;
  temperature: number;
  max_tokens: number;
  update_tokens: number;
  thinking: "off" | "low" | "high";
  recent_turns: number;
  budget_mode?: "auto" | "manual" | null;
  auto_context?: boolean;
}
export interface LocalConfig {
  model: string;
  context_length: number;
  eval_batch_size: 256 | 512 | 1024 | 2048;
  flash_attention: boolean;
  offload_kv_cache_to_gpu: boolean;
}
export interface Preferences {
  idea: ModelConfig;
  summary: ModelConfig;
  game: ModelConfig;
  local: LocalConfig;
  font_size: number;
  line_height: number;
  reading_width: number;
  link_names: boolean;
}
export interface Character {
  dossier?: {sex:string; death_date?:string|null; age_at_death?:number|null; life_status?:string|null; restrictions:string[]; conditions:{id:string;description:string;status:string;duration:string;since:number|null;until:number|null;restrictions:string[];evidence:string}[]};
  appearance_history?:{before?:string|null;after?:string|null;minute:number}[];
  portrait?:import("./Portrait").PortraitRef|null;
  silhouette?:string;
  procedural_portrait?:import("./workshop/proceduralPortrait").ProceduralPortrait|null;
  id: string;
  name: string;
  aliases?: string[];
  is_player: boolean;
  fields: Record<string, string>;
}
export interface Relation {
  source_id: string;
  target_id?: string;
  target_name?: string;
  text: string;
  change?: { direction: "up" | "down"; reason: string; turn?: number };
}
export interface Scene {
  weather?: import("./SceneClock").Weather|null;
  time: string;
  location: string;
  present_ids: string[];
  observed_ids?: string[];
}
export interface SocialRelation {
  id:string;kind:string;source_id:string;target_id:string;status:'active'|'closed';
  certainty:'known'|'suspected';outcome:string;since?:number|null;since_date?:string|null;until?:number|null;until_date?:string|null;
}
/** Canonical dossier directory; not an actor Knowledge projection. */
export type DossierPersonalRelation = Omit<SocialRelation, 'certainty'>;
export interface Genealogy {
  nodes:{id:string;name:string;life_status:string;birth_date?:string|null;portrait?:import("./Portrait").PortraitRef|null;silhouette?:string;procedural_portrait?:import("./workshop/proceduralPortrait").ProceduralPortrait|null}[];
  edges:SocialRelation[];
  kinship:{source_id:string;target_id:string;kind:string;lineage:string;generations?:number}[];
  truncated:boolean;
}
export interface ResidenceRoleView {
  id:string;actor_id:string;label:string;status:'active'|'closed';certainty:'known'|'suspected';
  organization?:string;kind?:string;field?:string|null;outcome:string;
  since:number|null;until:number|null;since_date:string|null;until_date:string|null;
}
export interface State {
  story_secrets?: { revealed: WorldFact[]; personal: Record<string, StorySecret[]>; world: StorySecret[] };
  npc_reviews?: import('./NpcReview').NpcReviews;
  narrative_policy?: {genre?: import('./GenreSettings').GenreConfig|null};
  campaign?: {title?:string;setting?:string;era?:string;genre?:string;description?:string;public_description?:string};
  world_summary?:string;
  summary?:string;
  communication_profile?: import('./CommunicationSettings').CommunicationProfile;
  phone?: import('./phone/types').PhoneState|null;
  residence_roles?:{residences:ResidenceRoleView[];roles:ResidenceRoleView[]};
  life_state?:{life_status:string;conditions:{id:string;description:string;status:string;duration:string}[];names:{previous:string;current:string;date:string|null;minute:number}[]}|null;
  genealogy?:Genealogy;
  protagonist_periods?:{actor_id:string;since:number;until:number|null}[];
  objective_relations?:SocialRelation[];
  dossier_personal_relations?:DossierPersonalRelation[];
  actor_capabilities?:{can_act:boolean;can_speak:boolean;can_move:boolean;conscious:boolean;can_perceive:boolean}|null;
  protagonist_required?:boolean;
  protagonist_id?: string;
  controlled_actor_id?: string|null;
  camera?: {scene_id:string;mode:'actor'|'observer';scope?:'world'|'scene';subject_id?:string|null;pov_actor_id?:string|null};
  notifications?:RuntimeNotice[];
  notification_history?:StoryNotice[];
  last_long_term_advance?: {current_label?:string;target_label?:string;automatic_limit?:number;rejected?:boolean;decision_played?:boolean;awaiting_decision?:boolean;continuation?:import('./LongTermAdvance').AdvanceRequest;period_count?:number;total_calls?:number;scene_calls?:number;next_stage?:'social_activity'|'arrival';stop_reason?:string;review_reason?:string;failure?:import('./advanceFailure').AdvanceFailure;interval_prepared?:boolean;status?:'complete'|'incomplete'|'developed'|'calendar_only'|'quiet';actual_target:number;requested_target:number;llm_calls:number;max_llm_calls:number;interruption:{kind:string}|null;decisions:{id:string;context:string;kind:string;domains?:string[]}[]}|null;
  last_time_skip?:{requested_duration:number;elapsed_minutes:number;interrupted:boolean;background_candidates:number;simulated_candidates?:number;skipped_candidates?:number;merged_candidates?:number;living_world_llm_calls?:number};
  world?: {objective_relations?:Record<string,SocialRelation & {fact_id?:string|null}>;version:number;characters:Record<string,{life_status?:string;location:string|null;minute:number|null;scene_id:string|null;situation?:string;birth_date?:string|null;age?:number|null;physical_state?:string;short_goal?:string;goals?:string[];intentions?:string[];emotion?:string;emotion_source_sequence?:number|null;value_history?:{id:string;before?:string|null;text:string;status:string;minute:number}[];lifecycle?:Record<string,{id:string;text:string;status:string;review_required?:string[]}[]>;obligations?:string[]}>;scenes:Record<string,{id:string;participants:string[];location:string;start_minute:number|null;end_minute:number|null;status:string}>;facts?:Record<string,WorldFact>;knowledge?:Record<string,Knowledge>;threads?:Record<string,Thread>;events?:Record<string,WorldEvent>;scheduled_events?:Record<string,ScheduledCommitment>;relationships?:Record<string,WorldRelation>};
  world_clock?: {stopped?:boolean;local?:{name:string;date:string|null;time:string;day:number;day_period:string};last_event_time:string;minute?:number;calendar?:import("./lib/worldTime").WorldCalendar;projection?:{date:string|null;time:string;day:number;day_period:string};nearby?:{id:string;date:string;kind:string;name:string|null;character_ids:string[]}[]};
  memory?: {id: string; summary: string; through_sequence: number; per_actor?:Record<string,{summary:string;through_sequence:number}>};
  scene: string;
  scene_meta?: Scene;
  sections: Record<string, string>;
  characters: Character[];
  relationships: Relation[];
  locations: { id?:string; name: string; text: string; parent_id?:string|null }[];
  story_notes: string;
  facts?: { text: string; known_by: string[]; turn: number }[];
  plans?: { text: string; status: string }[];
  events?: { text: string; character_ids: string[]; turn: number }[];
}
export interface World {
  presentation?: import("./ThemeProvider").Presentation;
  id: number;
  name: string;
  version: number;
  source_md: string;
  state: State;
  created_at: string;
  scene_meta: Scene;
}
export interface WorldItem {
  id: number;
  name: string;
  version: number;
  created_at: string;
}
export interface SaveItem {
  id: number;
  name: string;
  updated_at: string;
}
export interface Choice {
  interaction_channel?: "physical" | "call";
  action: string;
  speech: string;
}
export interface PresentationRoute {app?:string;action?:string;target?:string|null;physical_reconciliation?:boolean;surface:"physical"|"phone"|"call";actor_id?:string|null;call_id?:string|null;conversation_id?:string|null;physical_text?:string;physical_events?:{id:string;source_record_id:string;turn_id:number;order:number;minute:number;physical_text:string}[];call_text?:string}
export interface Turn {
  chronicle_available?: boolean;
  read_only_projection?: boolean;
  presentation?: PresentationRoute;
  changes?: {long_term_advance?:{actual_target:number;requested_target:number};chapter_number?:number;retry_chapter?:boolean;menu_available?:number;interpretation?:'pending'|'partial'|'deferred'|'applied';communication?: {rejected?: string[]}};
  pov_actor_id?: string|null;
  audience_json?: string;
  node_id: string;
  active_variant_id: string;
  memory_archived: boolean;
  variants: {id: string; ordinal: number; job_id: string | null; can_regenerate: boolean}[];
  id: number;
  sequence: number;
  user_text: string;
  assistant_text: string;
  choices: Choice[];
  kind: string;
  timing?: Record<string,number>|null;
}
export interface AdvanceProgress {
  stage:string; sequence:number; started:number; calls:number; previous_calls?:number; limit?:number; period?:number;
  start?:number; minute?:number; target?:number; start_label?:string; current_label?:string; target_label?:string;
  visible_changes:number; wishes?:number; confirmed:number;
}
export interface Job {
  advance_progress?:AdvanceProgress;
  empty_retry_token?: string | null;
  review_thinking?: string|null;
  review_reply_saved?: boolean;
  review_action?: 'fix'|'recheck';
  effective_config?: {provider:string;model:string;thinking:string;context_length:number;max_tokens:number} | null;
  pinned_config?: {provider:string;model:string;thinking:string;context_length:number;max_tokens:number};
  response_diagnostic?: {code:string;message:string;http_status?:number} | null;
  presentation?: PresentationRoute;
  attempt_epoch?: number;
  resumable?: boolean;
  replaces_id?:number|null;
  phase?: "scenario" | "world" | "retrying" | "validating" | "saving" | "editing" | "preview" | "proposing" | "developing" | "reviewing" | "improving" | "continuing" | "";
  progress_chars?: number;
  id: string;
  status: string;
  narrative: string;
  error: string;
  narrative_complete?: boolean;
  retry_allowed?: boolean;
  narrative_reauthor_required?: boolean;
  prose_correction_available?: boolean;
  chronology_correction_available?: boolean;
  kind: string;
  revision: number;
  live?: boolean;
  user_text?: string;
  published_revision?: number;
  warnings?: {section: string; reason: string; rejected: unknown}[];
}
export interface Save extends SaveItem {
  physical_choice_source?: {turn_id:number;variant_id:string}|null;
  world_id: number;
  state: State;
  revision: number;
  scene_meta: Scene;
  turns: Turn[];
  job: Job | null;
}
export interface Workspace {
  id: string;
  name: string;
  idea: string;
  summary: string;
  summary_complete: boolean;
  messages: { role: string; content: string }[];
  revision: number;
  job: Job | null;
}
const config: ModelConfig = {
  budget_mode: "auto",
  provider: "local",
  model: "local-model",
  context_length: 32768,
  temperature: 0.8,
  max_tokens: 2000,
  update_tokens: 4096,
  thinking: "off",
  recent_turns: 6,
};
export const defaults: Preferences = {
  idea: { ...config, temperature: 1, max_tokens: 6000 },
  summary: { ...config, max_tokens: 12000 },
  game: { ...config, auto_context:true },
  local: {
    model: "local-model",
    context_length: 16384,
    eval_batch_size: 512,
    flash_attention: true,
    offload_kv_cache_to_gpu: true,
  },
  font_size: 17,
  line_height: 1.8,
  reading_width: 820,
  link_names: true,
};
export const active = (job: Job | null | undefined) =>
  !!job && ["generating", "extracting", "validating"].includes(job.status);

export interface WorldFact {story_secret?:boolean;secret_subject_ids?:string[];id:string;text:string;secret:boolean;character_ids:string[];evidence?:string[]}
export interface Knowledge {actor_id:string;fact_id:string;status:string;source_event_id?:string|null;evidence?:string;revision?:number;replaced_by?:string|null}
export interface Thread {id:string;description:string;state:string;status:string;character_ids:string[];relevance:number;last_event_id?:string|null;source_event_id?:string|null}
export interface WorldEvent {id:string;text:string;participants:string[];witnesses:string[];minute:number|null;source_sequence:number;player_observed:boolean;fact_ids:string[]}
export interface WorldRelation {source_id:string;target_id:string;context:string;dimensions:Record<string,number|{direction:string;reason:string}>}

export interface ScheduledCommitment {
  id:string; description:string; character_ids:string[];
  status:'pending'|'resolved'|'cancelled'; outcome:string;
  context_category:string; interval_state:string|null; condition:string;
  start_label:string|null; end_label:string|null;
  temporal_projection:{precision:string; relevance:string; start_minute?:number|null; end_minute?:number|null};
  evidence:string; depends_on:string[];
}

/**
 * Shared TypeScript API contracts for RouterOS Assistant.
 * Kept in sync with FastAPI Pydantic schemas via `make contracts-gen`.
 */

export type ActionOperation = 'add' | 'set' | 'remove' | 'enable' | 'disable';
export type RiskLevel = 'low' | 'medium' | 'high';

export interface WebFigContext {
  url: string;
  router_host?: string | null;
  active_menu?: string | null;
  active_path?: string | null;
  routeros_version?: string | null;
  selected_item?: string | null;
  page_title?: string | null;
}

export interface ChatMessage {
  role: 'user' | 'assistant' | 'system';
  content: string;
}

export interface Citation {
  id: string;
  title: string;
  heading_path: string;
  source_url: string;
  score: number;
  snippet: string;
  routeros_path?: string | null;
}

export interface ActionProposal {
  id: string;
  summary: string;
  operation: ActionOperation;
  rest_path: string;
  cli_command: string;
  payload: Record<string, unknown>;
  current_state?: Record<string, unknown> | null;
  rollback_command: string;
  risk_level: RiskLevel;
  requires_confirmation: boolean;
  warnings: string[];
  citations: Citation[];
}

export interface ChatRequest {
  question: string;
  history?: ChatMessage[];
  context?: WebFigContext | null;
  top_k?: number | null;
  include_proposals?: boolean;
}

export interface ChatResponse {
  answer: string;
  grounded: boolean;
  confidence: number;
  citations: Citation[];
  proposals: ActionProposal[];
  warnings: string[];
  model: string;
  embedding_model: string;
  retrieval_count: number;
  latency_ms: number;
}

export interface ContextResponse {
  accepted: boolean;
  normalized_path?: string | null;
  menu_label?: string | null;
  doc_hints: string[];
  received_at: string;
}

export interface ProposeActionRequest {
  goal: string;
  context?: WebFigContext | null;
  router_url?: string | null;
}

export interface ProposeActionResponse {
  proposals: ActionProposal[];
  citations: Citation[];
  grounded: boolean;
  warnings: string[];
}

export interface ApplyActionRequest {
  proposal: ActionProposal;
  confirmed: boolean;
  dry_run?: boolean;
  router_url?: string | null;
  username?: string | null;
  password?: string | null;
}

export interface ApplyActionResponse {
  status: 'dry_run' | 'applied' | 'blocked' | 'rolled_back' | 'failed';
  proposal_id: string;
  message: string;
  diff: Record<string, { before: unknown; after: unknown }>;
  cli_preview: string;
  rollback_command: string;
  router_response?: Record<string, unknown> | null;
  warnings: string[];
}

export interface HealthResponse {
  status: 'ok' | 'degraded';
  version: string;
  qdrant_ok: boolean;
  qdrant_points: number;
  ollama_ok: boolean;
  llm_model: string;
  embedding_model: string;
}

export type AnswerVote = 'up' | 'down' | null;

export interface AnswerEvaluation {
  status: string;
  model: string | null;
  scores: {
    faithfulness: number;
    answer_relevance: number;
    context_precision: number;
    relevant_fraction: number;
  } | null;
}

export interface RouterReview {
  token: string;
  phrase: string;
  expires_in: number;
  router: string;
  username: string;
  operation: ActionOperation;
  method: 'PUT' | 'PATCH' | 'DELETE';
  path: string;
  body: Record<string, string> | null;
  current: Record<string, unknown> | null;
  impact: string;
  diff: ApplyActionResponse['diff'];
}

import axios from "axios";

const API_BASE = "http://127.0.0.1:8765";

export const api = axios.create({
  baseURL: API_BASE,
  timeout: 120000,
});

export interface ProviderKeysPayload {
  gemini_keys: string[];
  groq_keys: string[];
  openrouter_keys: string[];
}

export interface DocumentSummary {
  id: string;
  title: string;
  source_type: string;
  file_hash_sha256: string;
  chunk_count: number;
  preview: string;
  created_at: string;
}

export interface ChunkItem {
  id: string;
  document_id: string;
  chunk_index: number;
  page_number: number;
  section_heading?: string | null;
  paragraph_index?: number;
  content: string;
  created_at: string;
}

export interface DocumentDetail extends DocumentSummary {
  raw_text: string;
  chunks: ChunkItem[];
}

export interface SearchHit {
  chunk_id: string;
  document_id: string;
  document_title: string;
  chunk_index: number;
  page_number: number;
  section_heading?: string | null;
  content: string;
  rank: number;
}

export type FactCheckStatus =
  | "SUPPORTED"
  | "FACTUALLY_INCONSISTENT"
  | "INTERNAL_CONFLICT"
  | "POTENTIAL_INCONSISTENCY"
  | "MATH_OR_DATE_ERROR"
  | "LOGICAL_OR_STATISTICAL_GAP"
  | "NOT_EXTERNALLY_VERIFIABLE"
  | "UNVERIFIED";

export interface AuthoritativeSource {
  title: string;
  url: string;
  extract: string;
  source_name: string;
  discovery_platform?: string | null;
  publication_year?: number | null;
  authority_tier: string;
  relevance_score?: number;
  evaluation_status?: string;
}

export interface AuditTrailEntry {
  finding_id: string;
  claim_a: string;
  claim_b?: string | null;
  comparison_basis: string;
  classification: string;
  confidence: string;
  reason: string;
  recommended_correction?: string | null;
}

export interface FactCheckClaimItem {
  finding_id?: string | null;
  claim: string;
  quote: string;
  status: FactCheckStatus;
  explanation: string;
  confidence?: string | null;
  evidence_strength?: string | null;
  evidence_summary?: string | null;
  recommended_correction?: string | null;
  source_url?: string | null;
  source_name?: string | null;
  authority_tier?: string | null;
  section_heading?: string | null;
  page_number?: number | null;
}

export interface ExecutionDiagnostics {
  provider?: string | null;
  model?: string | null;
  request_status: string;
  parse_status: string;
  schema_validation_status: string;
  retries: number;
  failure_reason?: string | null;
  fallback_activated: boolean;
  subsystems: Record<string, string>;
}

export interface FactCheckReport {
  id: string;
  document_id: string;
  summary: string;
  provider_used: string;
  domain_detected: string;
  mode: string;
  status_note?: string | null;
  coverage_note?: string | null;
  total_claims_extracted?: number;
  total_claims_checked?: number;
  confirmed_contradictions_count?: number;
  potential_inconsistencies_count?: number;
  logical_gaps_count?: number;
  external_errors_count?: number;
  supported_count?: number;
  unverified_count?: number;
  sources_discovered_count?: number;
  sources_evaluated_count?: number;
  execution_diagnostics?: ExecutionDiagnostics | null;
  audit_trail?: AuditTrailEntry[];
  internal_conflicts: FactCheckClaimItem[];
  factual_checks: FactCheckClaimItem[];
  items: FactCheckClaimItem[];
  sources: AuthoritativeSource[];
  created_at: string;
}

export interface ChatCitation {
  document_id: string;
  document_title: string;
  chunk_index: number;
  excerpt: string;
}

export interface ChatResponse {
  question: string;
  answer: string;
  provider_used: string;
  mode?: string;
  citations: ChatCitation[];
}

export const MindVaultAPI = {
  checkHealth: async () => {
    const res = await api.get("/");
    return res.data;
  },

  getAiStatus: async (): Promise<{
    env_keys: Record<string, number>;
    total_env_keys: number;
  }> => {
    const res = await api.get("/ai/status");
    return res.data;
  },

  listDocuments: async (): Promise<DocumentSummary[]> => {
    const res = await api.get("/documents");
    return res.data.documents || [];
  },

  getDocument: async (docId: string): Promise<DocumentDetail> => {
    const res = await api.get(`/documents/${docId}`);
    return res.data;
  },

  deleteDocument: async (docId: string): Promise<void> => {
    await api.delete(`/documents/${docId}`);
  },

  ingestText: async (title: string, content: string) => {
    const res = await api.post("/documents/text", { title, content });
    return res.data;
  },

  uploadFile: async (file: File, apiKeys?: ProviderKeysPayload) => {
    const formData = new FormData();
    formData.append("file", file);
    if (apiKeys) {
      formData.append("api_keys", JSON.stringify(apiKeys));
    }
    const res = await api.post("/documents/upload", formData, {
      headers: { "Content-Type": "multipart/form-data" },
    });
    return res.data;
  },

  searchDocuments: async (query: string, documentId?: string): Promise<SearchHit[]> => {
    const res = await api.get("/documents/search", {
      params: { q: query, document_id: documentId || undefined, limit: 10 },
    });
    return res.data.results || [];
  },

  getLatestFactCheck: async (docId: string): Promise<FactCheckReport | null> => {
    const res = await api.get(`/documents/${docId}/fact-check`);
    return res.data.report || null;
  },

  runFactCheck: async (
    docId: string,
    apiKeys?: ProviderKeysPayload
  ): Promise<FactCheckReport> => {
    const res = await api.post(
      `/documents/${docId}/fact-check`,
      { api_keys: apiKeys || null },
      { timeout: 600000 }
    );
    return res.data;
  },

  askChat: async (
    question: string,
    documentId?: string,
    apiKeys?: ProviderKeysPayload
  ): Promise<ChatResponse> => {
    const res = await api.post("/chat/ask", {
      question,
      document_id: documentId || null,
      top_k: 6,
      api_keys: apiKeys || null,
    });
    return res.data;
  },

  testApiKeys: async (
    apiKeys?: ProviderKeysPayload
  ): Promise<{ status: string; provider: string; reply: string }> => {
    const res = await api.post("/ai/test-keys", apiKeys || null);
    return res.data;
  },

  exportFactCheck: async (
    docId: string
  ): Promise<{ saved_path: string; filename: string; markdown: string }> => {
    const res = await api.post(`/documents/${docId}/fact-check/export`);
    return res.data;
  },
};

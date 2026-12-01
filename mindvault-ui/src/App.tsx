import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Download,
  Eye,
  EyeOff,
  FileText,
  KeyRound,
  MessageSquare,
  Moon,
  RefreshCw,
  Search,
  ShieldAlert,
  Sun,
  Trash2,
  UploadCloud,
  X,
} from "lucide-react";
import {
  ChatCitation,
  DocumentDetail,
  DocumentSummary,
  FactCheckReport,
  FactCheckStatus,
  MindVaultAPI,
  ProviderKeysPayload,
  SearchHit,
} from "./api";
import "./App.css";

type TabId = "ingest" | "reader" | "factcheck" | "chat";
type ThemeMode = "light" | "dark";
type FactFilter = "ALL" | FactCheckStatus;

const STORAGE_KEYS_ID = "mindvault_ui_api_keys_v1";
const STORAGE_THEME_ID = "mindvault_theme_v1";

interface RawKeyInputs {
  gemini: string;
  groq: string;
  openrouter: string;
}

interface ChatMessage {
  sender: "user" | "ai";
  text: string;
  provider?: string;
  citations?: ChatCitation[];
}

const INITIAL_CHAT_MSG: ChatMessage = {
  sender: "ai",
  text: "Ask a question about your uploaded documents. Answers use only the stored sections and include citations when relevant.",
};

function parseKeyList(raw: string): string[] {
  return raw
    .split(/[\n,]+/)
    .map((k) => k.trim())
    .filter(Boolean);
}

function loadSavedKeys(): RawKeyInputs {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS_ID);
    if (!raw) return { gemini: "", groq: "", openrouter: "" };
    const parsed = JSON.parse(raw);
    return {
      gemini: parsed.gemini || "",
      groq: parsed.groq || "",
      openrouter: parsed.openrouter || "",
    };
  } catch {
    return { gemini: "", groq: "", openrouter: "" };
  }
}

function loadSavedTheme(): ThemeMode {
  try {
    const saved = localStorage.getItem(STORAGE_THEME_ID);
    return saved === "dark" ? "dark" : "light";
  } catch {
    return "light";
  }
}

function formatStatusLabel(status: FactCheckStatus): string {
  switch (status) {
    case "SUPPORTED":
      return "Supported";
    case "FACTUALLY_INCONSISTENT":
      return "Factually Inconsistent";
    case "INTERNAL_CONFLICT":
      return "Internal Conflict";
    default:
      return "Unverified";
  }
}

function countWords(text: string): number {
  const trimmed = text.trim();
  if (!trimmed) return 0;
  return trimmed.split(/\s+/).length;
}

/**
 * Safely parse inline **bold** and `code` spans into React nodes (no HTML injection).
 */
function renderInlineTokens(text: string): React.ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={i}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code key={i} className="inline-code">
          {part.slice(1, -1)}
        </code>
      );
    }
    return <React.Fragment key={i}>{part}</React.Fragment>;
  });
}

/**
 * Render AI replies cleanly into paragraphs, unordered lists, and ordered lists.
 */
function renderFormattedMessage(text: string): React.ReactNode {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let ulItems: string[] = [];
  let olItems: string[] = [];
  let paraLines: string[] = [];

  const flushPara = () => {
    if (paraLines.length > 0) {
      const joined = paraLines.join(" ").trim();
      if (joined) {
        blocks.push(<p key={`p-${blocks.length}`}>{renderInlineTokens(joined)}</p>);
      }
      paraLines = [];
    }
  };

  const flushUl = () => {
    if (ulItems.length > 0) {
      blocks.push(
        <ul key={`ul-${blocks.length}`} className="chat-list">
          {ulItems.map((item, idx) => (
            <li key={idx}>{renderInlineTokens(item)}</li>
          ))}
        </ul>
      );
      ulItems = [];
    }
  };

  const flushOl = () => {
    if (olItems.length > 0) {
      blocks.push(
        <ol key={`ol-${blocks.length}`} className="chat-list">
          {olItems.map((item, idx) => (
            <li key={idx}>{renderInlineTokens(item)}</li>
          ))}
        </ol>
      );
      olItems = [];
    }
  };

  for (const line of lines) {
    const trimmed = line.trim();
    const ulMatch = trimmed.match(/^[-*•]\s+(.+)$/);
    const olMatch = trimmed.match(/^\d+[.)]\s+(.+)$/);

    if (!trimmed) {
      flushPara();
      flushUl();
      flushOl();
    } else if (ulMatch) {
      flushPara();
      flushOl();
      ulItems.push(ulMatch[1]);
    } else if (olMatch) {
      flushPara();
      flushUl();
      olItems.push(olMatch[1]);
    } else {
      flushUl();
      flushOl();
      paraLines.push(trimmed);
    }
  }

  flushPara();
  flushUl();
  flushOl();

  return <div className="formatted-prose">{blocks}</div>;
}

/**
 * Highlight matched search keywords cleanly via React <mark> elements.
 */
function highlightKeywords(text: string, query: string): React.ReactNode {
  const terms = query
    .trim()
    .split(/\s+/)
    .map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
    .filter((t) => t.length > 1);
  if (terms.length === 0) return text;

  const regex = new RegExp(`(${terms.join("|")})`, "gi");
  const segments = text.split(regex);
  return segments.map((seg, i) =>
    i % 2 === 1 ? (
      <mark key={i} className="search-highlight">
        {seg}
      </mark>
    ) : (
      <React.Fragment key={i}>{seg}</React.Fragment>
    )
  );
}

export function App() {
  const [theme, setTheme] = useState<ThemeMode>(loadSavedTheme);
  const [activeTab, setActiveTab] = useState<TabId>("ingest");
  const [backendOnline, setBackendOnline] = useState(false);

  // Documents state
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [selectedDocId, setSelectedDocId] = useState<string>("");
  const [selectedDoc, setSelectedDoc] = useState<DocumentDetail | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  // Ingestion state
  const [pasteTitle, setPasteTitle] = useState("");
  const [pasteContent, setPasteContent] = useState("");
  const [isDragging, setIsDragging] = useState(false);
  const [ingestLoading, setIngestLoading] = useState(false);
  const [ingestMessage, setIngestMessage] = useState<{ type: "ok" | "err"; text: string } | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Reader search state
  const [readerSearch, setReaderSearch] = useState("");
  const [activeSearchQuery, setActiveSearchQuery] = useState("");
  const [searchHits, setSearchHits] = useState<SearchHit[] | null>(null);

  // Fact-check state
  const [factReport, setFactReport] = useState<FactCheckReport | null>(null);
  const [factFilter, setFactFilter] = useState<FactFilter>("ALL");
  const [factLoading, setFactLoading] = useState(false);
  const [factError, setFactError] = useState<string | null>(null);
  const [factSuccess, setFactSuccess] = useState<string | null>(null);

  // Chat state
  const [chatScopeDocId, setChatScopeDocId] = useState<string>("");
  const [chatInput, setChatInput] = useState("");
  const [chatLoading, setChatLoading] = useState(false);
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([INITIAL_CHAT_MSG]);
  const [expandedSources, setExpandedSources] = useState<Record<number, boolean>>({});
  const chatEndRef = useRef<HTMLDivElement>(null);

  // API Keys Modal
  const [keysModalOpen, setKeysModalOpen] = useState(false);
  const [rawKeys, setRawKeys] = useState<RawKeyInputs>(loadSavedKeys);
  const [showKeys, setShowKeys] = useState(false);
  const [testLoading, setTestLoading] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);

  const buildKeysPayload = (): ProviderKeysPayload => ({
    gemini_keys: parseKeyList(rawKeys.gemini),
    groq_keys: parseKeyList(rawKeys.groq),
    openrouter_keys: parseKeyList(rawKeys.openrouter),
  });

  const configuredKeyCount =
    parseKeyList(rawKeys.gemini).length +
    parseKeyList(rawKeys.groq).length +
    parseKeyList(rawKeys.openrouter).length;

  const toggleTheme = () => {
    const next: ThemeMode = theme === "light" ? "dark" : "light";
    setTheme(next);
    localStorage.setItem(STORAGE_THEME_ID, next);
  };

  // Poll backend health every 1.5s
  useEffect(() => {
    let active = true;
    const poll = async () => {
      try {
        await MindVaultAPI.checkHealth();
        if (active) setBackendOnline(true);
      } catch {
        if (active) setBackendOnline(false);
      }
    };

    poll();
    const timer = setInterval(poll, 1500);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (backendOnline) {
      refreshDocuments();
    }
  }, [backendOnline]);

  useEffect(() => {
    if (!selectedDocId || !backendOnline) {
      setSelectedDoc(null);
      setFactReport(null);
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        const [detail, fc] = await Promise.all([
          MindVaultAPI.getDocument(selectedDocId),
          MindVaultAPI.getLatestFactCheck(selectedDocId),
        ]);
        if (!cancelled) {
          setSelectedDoc(detail);
          setFactReport(fc);
          setFactFilter("ALL");
          setFactError(null);
          setFactSuccess(null);
        }
      } catch (err) {
        console.error("Failed to load document detail", err);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selectedDocId, backendOnline]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [chatMessages, chatLoading]);

  const refreshDocuments = async (selectId?: string) => {
    try {
      const list = await MindVaultAPI.listDocuments();
      setDocuments(list);
      if (selectId) {
        setSelectedDocId(selectId);
      } else if (!selectedDocId && list.length > 0) {
        setSelectedDocId(list[0].id);
      } else if (selectedDocId && !list.some((d) => d.id === selectedDocId)) {
        setSelectedDocId(list[0]?.id || "");
      }
    } catch (err) {
      console.error("Failed to list documents", err);
    }
  };

  const handlePasteSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pasteTitle.trim() || !pasteContent.trim()) return;
    setIngestLoading(true);
    setIngestMessage(null);
    try {
      const created = await MindVaultAPI.ingestText(pasteTitle.trim(), pasteContent.trim());
      setPasteTitle("");
      setPasteContent("");
      setIngestMessage({
        type: "ok",
        text: `Saved "${created.title}" across ${created.chunk_count} sections.`,
      });
      await refreshDocuments(created.id);
      setActiveTab("reader");
    } catch (err: any) {
      setIngestMessage({
        type: "err",
        text: err.response?.data?.detail || err.message || "Failed to save text.",
      });
    } finally {
      setIngestLoading(false);
    }
  };

  const handleFileUpload = async (file: File) => {
    setIngestLoading(true);
    setIngestMessage(null);
    try {
      const created = await MindVaultAPI.uploadFile(file);
      setIngestMessage({
        type: "ok",
        text: `Added "${created.title}" (${created.chunk_count} sections).`,
      });
      await refreshDocuments(created.id);
      setActiveTab("reader");
    } catch (err: any) {
      setIngestMessage({
        type: "err",
        text: err.response?.data?.detail || err.message || "File upload failed.",
      });
    } finally {
      setIngestLoading(false);
    }
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      handleFileUpload(e.dataTransfer.files[0]);
    }
  };

  const handleDeleteDoc = async (docId: string, title: string) => {
    try {
      await MindVaultAPI.deleteDocument(docId);
      setConfirmDeleteId(null);
      setIngestMessage({ type: "ok", text: `Removed "${title}".` });
      if (chatScopeDocId === docId) setChatScopeDocId("");
      await refreshDocuments();
    } catch (err: any) {
      setIngestMessage({
        type: "err",
        text: err.response?.data?.detail || "Failed to delete document.",
      });
    }
  };

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    const q = readerSearch.trim();
    if (!q) {
      setSearchHits(null);
      setActiveSearchQuery("");
      return;
    }
    try {
      const hits = await MindVaultAPI.searchDocuments(q);
      setActiveSearchQuery(q);
      setSearchHits(hits);
    } catch (err) {
      console.error("Search failed", err);
    }
  };

  const handleRunFactCheck = async () => {
    if (!selectedDocId) return;
    setFactLoading(true);
    setFactError(null);
    setFactSuccess(null);
    try {
      const report = await MindVaultAPI.runFactCheck(selectedDocId, buildKeysPayload());
      setFactReport(report);
      setFactFilter("ALL");
    } catch (err: any) {
      setFactError(
        err.response?.data?.detail ||
          err.message ||
          "Fact-check failed. Check your keys in API Keys."
      );
    } finally {
      setFactLoading(false);
    }
  };

  const handleExportFactCheck = async () => {
    if (!factReport || !selectedDoc) return;
    setFactError(null);
    setFactSuccess(null);
    try {
      const res = await MindVaultAPI.exportFactCheck(selectedDoc.id);
      let copied = false;
      try {
        await navigator.clipboard.writeText(res.markdown);
        copied = true;
      } catch {
        copied = false;
      }
      setFactSuccess(
        `Saved ${res.filename} to ${res.saved_path}${copied ? " (and copied to clipboard)" : ""}.`
      );
    } catch (err: any) {
      setFactError(err.response?.data?.detail || err.message || "Failed to export report.");
    }
  };

  const handleAskChat = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!chatInput.trim() || chatLoading) return;
    const q = chatInput.trim();
    setChatInput("");
    setChatMessages((prev) => [...prev, { sender: "user", text: q }]);
    setChatLoading(true);

    try {
      const res = await MindVaultAPI.askChat(q, chatScopeDocId || undefined, buildKeysPayload());
      setChatMessages((prev) => [
        ...prev,
        {
          sender: "ai",
          text: res.answer,
          provider: res.provider_used,
          citations: res.citations,
        },
      ]);
    } catch (err: any) {
      const msg =
        err.response?.data?.detail ||
        "Could not reach an AI provider. Check your keys in API Keys or confirm the app is running.";
      setChatMessages((prev) => [...prev, { sender: "ai", text: msg }]);
    } finally {
      setChatLoading(false);
    }
  };

  const handleClearChat = () => {
    setChatMessages([INITIAL_CHAT_MSG]);
    setExpandedSources({});
  };

  const saveKeysToStorage = () => {
    localStorage.setItem(STORAGE_KEYS_ID, JSON.stringify(rawKeys));
    setTestResult(null);
    setKeysModalOpen(false);
  };

  const handleTestKeys = async () => {
    setTestLoading(true);
    setTestResult(null);
    try {
      const res = await MindVaultAPI.testApiKeys(buildKeysPayload());
      setTestResult({
        ok: true,
        text: `Connected successfully via ${res.provider}.`,
      });
    } catch (err: any) {
      setTestResult({
        ok: false,
        text: err.response?.data?.detail || err.message || "Connection test failed.",
      });
    } finally {
      setTestLoading(false);
    }
  };

  const factCounts = useMemo(() => {
    const counts = {
      ALL: 0,
      INTERNAL_CONFLICT: 0,
      FACTUALLY_INCONSISTENT: 0,
      SUPPORTED: 0,
      UNVERIFIED: 0,
    };
    if (!factReport) return counts;
    counts.ALL = factReport.items.length;
    for (const item of factReport.items) {
      counts[item.status] = (counts[item.status] || 0) + 1;
    }
    return counts;
  }, [factReport]);

  const filteredFactItems = useMemo(() => {
    if (!factReport) return [];
    if (factFilter === "ALL") return factReport.items;
    return factReport.items.filter((i) => i.status === factFilter);
  }, [factReport, factFilter]);

  return (
    <div className="mv-app" data-theme={theme}>
      {/* Sidebar */}
      <aside className="mv-sidebar">
        <div className="mv-brand-row">
          <div className="mv-brand">
            <BookOpen className="mv-brand-icon" size={22} />
            <div className="mv-brand-text">
              <h2>MindVault</h2>
              <span className="mv-version">v1.0.0</span>
            </div>
          </div>
          <button
            className="theme-toggle-btn"
            onClick={toggleTheme}
            title={theme === "light" ? "Switch to Dark mode" : "Switch to Light mode"}
            aria-label="Toggle color theme"
          >
            {theme === "light" ? <Moon size={16} /> : <Sun size={16} />}
          </button>
        </div>

        <nav className="mv-nav">
          <button
            className={`mv-nav-item ${activeTab === "ingest" ? "active" : ""}`}
            onClick={() => setActiveTab("ingest")}
          >
            <UploadCloud size={17} />
            <span>Library & Import</span>
          </button>

          <button
            className={`mv-nav-item ${activeTab === "reader" ? "active" : ""}`}
            onClick={() => setActiveTab("reader")}
          >
            <FileText size={17} />
            <span>Reader & Search</span>
          </button>

          <button
            className={`mv-nav-item ${activeTab === "factcheck" ? "active" : ""}`}
            onClick={() => setActiveTab("factcheck")}
          >
            <ShieldAlert size={17} />
            <span>Fact-Check</span>
          </button>

          <button
            className={`mv-nav-item ${activeTab === "chat" ? "active" : ""}`}
            onClick={() => setActiveTab("chat")}
          >
            <MessageSquare size={17} />
            <span>Document Chat</span>
          </button>
        </nav>

        <div className="mv-sidebar-footer">
          <button
            className="mv-keys-btn"
            onClick={() => {
              setTestResult(null);
              setKeysModalOpen(true);
            }}
          >
            <KeyRound size={15} />
            <span>
              API Keys {configuredKeyCount > 0 ? `(${configuredKeyCount} saved)` : "(Settings)"}
            </span>
          </button>

          <div className="mv-status-card">
            <div className="mv-status-header">
              <span className={`status-dot ${backendOnline ? "online" : "offline"}`} />
              <span>{backendOnline ? "Ready" : "Starting up..."}</span>
            </div>
            <button className="mv-refresh-btn" onClick={() => refreshDocuments()}>
              <RefreshCw size={12} /> {documents.length} document{documents.length === 1 ? "" : "s"}
            </button>
          </div>
        </div>
      </aside>

      {/* Main Content */}
      <main className="mv-main">
        {/* TAB 1: LIBRARY & IMPORT */}
        {activeTab === "ingest" && (
          <section className="mv-pane">
            <header className="pane-header">
              <h1>Library & Import</h1>
              <p>Add PDF, TXT, or Markdown files, or paste notes directly.</p>
            </header>

            {ingestMessage && (
              <div className={`feedback-banner ${ingestMessage.type}`}>{ingestMessage.text}</div>
            )}

            <div
              className={`ingest-drop-zone ${isDragging ? "dragging" : ""}`}
              onDrop={handleDrop}
              onDragOver={(e) => {
                e.preventDefault();
                setIsDragging(true);
              }}
              onDragLeave={() => setIsDragging(false)}
              onClick={() => fileInputRef.current?.click()}
            >
              <input
                type="file"
                ref={fileInputRef}
                style={{ display: "none" }}
                accept=".pdf,.txt,.md"
                onChange={(e) => {
                  if (e.target.files?.[0]) {
                    handleFileUpload(e.target.files[0]);
                    e.target.value = "";
                  }
                }}
              />
              <UploadCloud size={32} className="drop-icon" />
              <p>
                {ingestLoading
                  ? "Reading document..."
                  : "Drop a .pdf, .txt, or .md file here, or click to choose"}
              </p>
              <span className="drop-subtext">Up to 25 MB • Stored locally</span>
            </div>

            <div className="two-col-grid">
              <div className="mv-card">
                <h3>Paste Notes</h3>
                <form className="mv-form" onSubmit={handlePasteSubmit}>
                  <input
                    type="text"
                    placeholder="Title (e.g., Biology Chapter 4)"
                    value={pasteTitle}
                    onChange={(e) => setPasteTitle(e.target.value)}
                    required
                  />
                  <textarea
                    rows={8}
                    placeholder="Paste lecture notes, drafts, or articles here..."
                    value={pasteContent}
                    onChange={(e) => setPasteContent(e.target.value)}
                    required
                  />
                  <button
                    type="submit"
                    className="btn-primary"
                    disabled={ingestLoading || !backendOnline}
                  >
                    {ingestLoading ? "Saving..." : "Save Note"}
                  </button>
                </form>
              </div>

              <div className="mv-card">
                <div className="card-top-action">
                  <h3>Your Documents ({documents.length})</h3>
                </div>
                <div className="doc-list-scroll">
                  {documents.length === 0 ? (
                    <div className="empty-state">
                      <FileText size={28} />
                      <p>Your library is empty. Import a file or paste a note to get started.</p>
                    </div>
                  ) : (
                    documents.map((doc) => (
                      <div
                        key={doc.id}
                        className={`doc-list-item ${selectedDocId === doc.id ? "selected" : ""}`}
                        onClick={() => {
                          setSelectedDocId(doc.id);
                          setActiveTab("reader");
                        }}
                      >
                        <div className="doc-list-info">
                          <strong>{doc.title}</strong>
                          <span className="doc-meta">
                            {doc.source_type.toUpperCase()} • {doc.chunk_count} sections
                          </span>
                          <p className="doc-preview">{doc.preview}</p>
                        </div>

                        {confirmDeleteId === doc.id ? (
                          <div
                            className="inline-confirm"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <span>Delete?</span>
                            <button
                              className="confirm-yes"
                              onClick={() => handleDeleteDoc(doc.id, doc.title)}
                            >
                              Yes
                            </button>
                            <button
                              className="confirm-no"
                              onClick={() => setConfirmDeleteId(null)}
                            >
                              No
                            </button>
                          </div>
                        ) : (
                          <button
                            className="icon-danger-btn"
                            title="Delete document"
                            onClick={(e) => {
                              e.stopPropagation();
                              setConfirmDeleteId(doc.id);
                            }}
                          >
                            <Trash2 size={15} />
                          </button>
                        )}
                      </div>
                    ))
                  )}
                </div>
              </div>
            </div>
          </section>
        )}

        {/* TAB 2: READER & SEARCH */}
        {activeTab === "reader" && (
          <section className="mv-pane">
            <header className="pane-header reader-header-row">
              <div>
                <h1>Reader & Search</h1>
                <p>Read stored text section by section or search keywords across your library.</p>
              </div>
              <select
                className="doc-selector"
                value={selectedDocId}
                onChange={(e) => setSelectedDocId(e.target.value)}
              >
                {documents.length === 0 && <option value="">No documents yet</option>}
                {documents.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.title} ({d.chunk_count} sections)
                  </option>
                ))}
              </select>
            </header>

            <form className="search-bar-row" onSubmit={handleSearch}>
              <input
                type="text"
                placeholder="Search keywords across your documents..."
                value={readerSearch}
                onChange={(e) => {
                  setReaderSearch(e.target.value);
                  if (!e.target.value.trim()) {
                    setSearchHits(null);
                    setActiveSearchQuery("");
                  }
                }}
              />
              <button type="submit" className="btn-primary">
                <Search size={15} /> Search
              </button>
              {searchHits !== null && (
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => {
                    setReaderSearch("");
                    setActiveSearchQuery("");
                    setSearchHits(null);
                  }}
                >
                  Clear
                </button>
              )}
            </form>

            {searchHits !== null ? (
              <div className="mv-card">
                <h3 style={{ marginBottom: 12 }}>Search Results ({searchHits.length})</h3>
                {searchHits.length === 0 ? (
                  <p className="muted-text">No matching sections found.</p>
                ) : (
                  <div className="chunks-list">
                    {searchHits.map((hit) => (
                      <div key={hit.chunk_id} className="chunk-card">
                        <div className="chunk-card-header">
                          <strong>
                            {hit.document_title} — Section {hit.chunk_index + 1} (Page{" "}
                            {hit.page_number})
                          </strong>
                          <button
                            className="btn-secondary"
                            onClick={() => {
                              setSelectedDocId(hit.document_id);
                              setSearchHits(null);
                            }}
                          >
                            Open
                          </button>
                        </div>
                        <p>{highlightKeywords(hit.content, activeSearchQuery)}</p>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ) : !selectedDoc ? (
              <div className="mv-card empty-state">
                <BookOpen size={34} />
                <p>Select or import a document to read it here.</p>
              </div>
            ) : (
              <div className="two-col-grid">
                <div className="mv-card reader-panel">
                  <div className="card-top-action">
                    <h3>{selectedDoc.title}</h3>
                    <div className="header-controls">
                      <span className="pill">
                        {countWords(selectedDoc.raw_text).toLocaleString()} words
                      </span>
                      <span className="pill">{selectedDoc.source_type.toUpperCase()}</span>
                    </div>
                  </div>
                  <div className="reader-raw-text">{selectedDoc.raw_text}</div>
                </div>

                <div className="mv-card reader-panel">
                  <div className="card-top-action">
                    <h3>Sections ({selectedDoc.chunks.length})</h3>
                    <button className="btn-primary" onClick={() => setActiveTab("factcheck")}>
                      <ShieldAlert size={15} /> Fact-Check
                    </button>
                  </div>
                  <div className="chunks-list">
                    {selectedDoc.chunks.map((c) => (
                      <div key={c.id} className="chunk-card">
                        <div className="chunk-card-header">
                          <span className="pill">Section {c.chunk_index + 1}</span>
                          <span className="muted-text">Page {c.page_number}</span>
                        </div>
                        <p>{c.content}</p>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </section>
        )}

        {/* TAB 3: FACT-CHECK */}
        {activeTab === "factcheck" && (
          <section className="mv-pane">
            <header className="pane-header reader-header-row">
              <div>
                <h1>Fact-Check & Consistency</h1>
                <p>
                  Reviews key claims, spots conflicting numbers or dates, and checks Wikipedia when
                  online.
                </p>
              </div>
              <div className="header-controls">
                <select
                  className="doc-selector"
                  value={selectedDocId}
                  onChange={(e) => setSelectedDocId(e.target.value)}
                >
                  {documents.length === 0 && <option value="">No documents yet</option>}
                  {documents.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.title}
                    </option>
                  ))}
                </select>
                {factReport && (
                  <button
                    className="btn-secondary"
                    onClick={handleExportFactCheck}
                    title="Download report as Markdown"
                  >
                    <Download size={15} /> Export Report
                  </button>
                )}
                <button
                  className="btn-primary"
                  onClick={handleRunFactCheck}
                  disabled={!selectedDocId || factLoading || !backendOnline}
                >
                  <ShieldAlert size={15} />
                  {factLoading ? "Checking..." : "Run Fact-Check"}
                </button>
              </div>
            </header>

            {selectedDoc && selectedDoc.raw_text.length > 12000 && (
              <div className="info-banner">
                Note: This document has {selectedDoc.raw_text.length.toLocaleString()} characters.
                Fact-Check reviews the first 12,000 characters, while Document Chat searches the
                entire document.
              </div>
            )}

            {factError && <div className="feedback-banner err">{factError}</div>}
            {factSuccess && <div className="feedback-banner ok">{factSuccess}</div>}

            {!selectedDocId ? (
              <div className="mv-card empty-state">
                <ShieldAlert size={34} />
                <p>Import a document first to run a fact-check.</p>
              </div>
            ) : !factReport ? (
              <div className="mv-card empty-state">
                <CheckCircle2 size={34} />
                <p>
                  Click <strong>Run Fact-Check</strong> to review claims and check for
                  inconsistencies. Make sure at least one API key is configured under API Keys.
                </p>
              </div>
            ) : (
              <div className="fact-report-container">
                <div className="mv-card fact-summary-card">
                  <div className="card-top-action">
                    <h3>Summary</h3>
                    <span className="pill">{factReport.provider_used}</span>
                  </div>
                  <p>{factReport.summary}</p>
                  {factReport.wikipedia_sources.length > 0 && (
                    <div className="wiki-refs">
                      <strong>Wikipedia checked:</strong>
                      {factReport.wikipedia_sources.map((w, i) => (
                        <a key={i} href={w.url} target="_blank" rel="noreferrer">
                          {w.title}
                        </a>
                      ))}
                    </div>
                  )}
                </div>

                <div className="filter-pills-row">
                  {(
                    [
                      ["ALL", `All (${factCounts.ALL})`],
                      ["INTERNAL_CONFLICT", `Internal Conflict (${factCounts.INTERNAL_CONFLICT})`],
                      [
                        "FACTUALLY_INCONSISTENT",
                        `Factually Inconsistent (${factCounts.FACTUALLY_INCONSISTENT})`,
                      ],
                      ["SUPPORTED", `Supported (${factCounts.SUPPORTED})`],
                      ["UNVERIFIED", `Unverified (${factCounts.UNVERIFIED})`],
                    ] as Array<[FactFilter, string]>
                  ).map(([key, label]) => (
                    <button
                      key={key}
                      className={`filter-pill ${factFilter === key ? "active" : ""}`}
                      onClick={() => setFactFilter(key)}
                    >
                      {label}
                    </button>
                  ))}
                </div>

                <div className="claims-grid">
                  {filteredFactItems.length === 0 ? (
                    <div className="mv-card muted-text">No claims match this filter.</div>
                  ) : (
                    filteredFactItems.map((item, idx) => (
                      <div key={idx} className={`fact-card status-${item.status}`}>
                        <div className="fact-card-header">
                          <span className={`status-badge badge-${item.status}`}>
                            {formatStatusLabel(item.status)}
                          </span>
                          {item.source_url && (
                            <a
                              href={item.source_url}
                              target="_blank"
                              rel="noreferrer"
                              className="wiki-link"
                            >
                              Reference
                            </a>
                          )}
                        </div>
                        <h4>{item.claim}</h4>
                        {item.quote && (
                          <blockquote className="fact-quote">“{item.quote}”</blockquote>
                        )}
                        <p className="fact-explanation">{item.explanation}</p>
                      </div>
                    ))
                  )}
                </div>
              </div>
            )}
          </section>
        )}

        {/* TAB 4: GROUNDED CHAT */}
        {activeTab === "chat" && (
          <section className="mv-pane chat-pane">
            <header className="pane-header reader-header-row">
              <div>
                <h1>Document Chat</h1>
                <p>Questions are answered strictly from your stored documents.</p>
              </div>
              <div className="header-controls">
                <select
                  className="doc-selector"
                  value={chatScopeDocId}
                  onChange={(e) => setChatScopeDocId(e.target.value)}
                >
                  <option value="">All Documents ({documents.length})</option>
                  {documents.map((d) => (
                    <option key={d.id} value={d.id}>
                      Only: {d.title}
                    </option>
                  ))}
                </select>
                <button className="btn-secondary" onClick={handleClearChat}>
                  Clear Chat
                </button>
              </div>
            </header>

            <div className="chat-box">
              <div className="chat-messages">
                {chatMessages.map((msg, idx) => {
                  const hasCitations = Boolean(msg.citations && msg.citations.length > 0);
                  const isExpanded = Boolean(expandedSources[idx]);
                  return (
                    <div key={idx} className={`chat-bubble ${msg.sender}`}>
                      <div className="bubble-header">
                        <span>
                          {msg.sender === "ai"
                            ? `MindVault${
                                msg.provider && msg.provider !== "none"
                                  ? ` · ${msg.provider}`
                                  : ""
                              }`
                            : "You"}
                        </span>
                      </div>
                      <div className="bubble-text">
                        {msg.sender === "ai" ? renderFormattedMessage(msg.text) : msg.text}
                      </div>

                      {hasCitations && msg.citations && (
                        <div className="sources-toggle-wrap">
                          <button
                            type="button"
                            className="sources-toggle-btn"
                            onClick={() =>
                              setExpandedSources((prev) => ({ ...prev, [idx]: !prev[idx] }))
                            }
                          >
                            {isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                            <span>Sources ({msg.citations.length})</span>
                          </button>

                          {isExpanded && (
                            <div className="citations-box">
                              {msg.citations.map((cit, cIdx) => (
                                <div key={cIdx} className="citation-chip">
                                  <strong>
                                    [{cit.document_title} | Section {cit.chunk_index + 1}]
                                  </strong>{" "}
                                  <span>{cit.excerpt}</span>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}

                {chatLoading && (
                  <div className="chat-bubble ai thinking-bubble">
                    <div className="bubble-header">
                      <span>MindVault</span>
                    </div>
                    <div className="muted-text">Thinking...</div>
                  </div>
                )}
                <div ref={chatEndRef} />
              </div>

              <form className="chat-input-row" onSubmit={handleAskChat}>
                <input
                  type="text"
                  placeholder="Ask a question about your documents..."
                  value={chatInput}
                  onChange={(e) => setChatInput(e.target.value)}
                  disabled={chatLoading}
                />
                <button
                  type="submit"
                  className="btn-primary"
                  disabled={chatLoading || !backendOnline}
                >
                  {chatLoading ? "Sending..." : "Send"}
                </button>
              </form>
            </div>
          </section>
        )}
      </main>

      {/* API Keys Modal */}
      {keysModalOpen && (
        <div className="modal-backdrop" onClick={() => setKeysModalOpen(false)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="card-top-action">
              <h3>API Keys Settings</h3>
              <div className="header-controls">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setShowKeys((s) => !s)}
                >
                  {showKeys ? <EyeOff size={14} /> : <Eye size={14} />}
                  {showKeys ? "Hide" : "Show"}
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setKeysModalOpen(false)}
                  aria-label="Close settings"
                >
                  <X size={15} />
                </button>
              </div>
            </div>

            <p className="muted-text" style={{ marginBottom: 14 }}>
              Enter one or more comma-separated keys per provider. Keys stay in browser{" "}
              <code>localStorage</code> and MindVault automatically rotates on rate limits.
            </p>

            {testResult && (
              <div className={`feedback-banner ${testResult.ok ? "ok" : "err"}`}>
                {testResult.text}
              </div>
            )}

            <div className="mv-form">
              <label>Google Gemini API Key(s)</label>
              <input
                type={showKeys ? "text" : "password"}
                placeholder="Paste one or multiple comma-separated keys"
                value={rawKeys.gemini}
                onChange={(e) => setRawKeys({ ...rawKeys, gemini: e.target.value })}
              />

              <label>Groq API Key(s)</label>
              <input
                type={showKeys ? "text" : "password"}
                placeholder="Paste one or multiple comma-separated keys"
                value={rawKeys.groq}
                onChange={(e) => setRawKeys({ ...rawKeys, groq: e.target.value })}
              />

              <label>OpenRouter API Key(s)</label>
              <input
                type={showKeys ? "text" : "password"}
                placeholder="Paste one or multiple comma-separated keys"
                value={rawKeys.openrouter}
                onChange={(e) => setRawKeys({ ...rawKeys, openrouter: e.target.value })}
              />

              <div className="modal-actions-row">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={handleTestKeys}
                  disabled={testLoading || !backendOnline}
                >
                  {testLoading ? "Testing..." : "Test Connection"}
                </button>

                <div className="header-controls">
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => {
                      const empty = { gemini: "", groq: "", openrouter: "" };
                      setRawKeys(empty);
                      setTestResult(null);
                      localStorage.removeItem(STORAGE_KEYS_ID);
                    }}
                  >
                    Clear All
                  </button>
                  <button type="button" className="btn-primary" onClick={saveKeysToStorage}>
                    Save Keys
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default App;

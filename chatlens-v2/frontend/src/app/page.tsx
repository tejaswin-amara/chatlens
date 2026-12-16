"use client";

import React, { useState, useEffect, useRef, useCallback } from "react";
import { Menu, X, Search } from "lucide-react";
import {
  GoogleAuthProvider,
  onAuthStateChanged,
  signInWithPopup,
  signOut,
  type User,
} from "firebase/auth";

import type { Chat, Message, ChatStats, GlobalStats, AiCardData, ToastData } from "@/types";
import { ApiError, useApi } from "@/hooks/useApi";
import { auth, isFirebaseConfigured } from "@/lib/firebase";

import Sidebar from "@/components/Sidebar";
import ChatHeader from "@/components/ChatHeader";
import { MessageList } from "@/components/MessageList";
import { Dashboard } from "@/components/Dashboard";
import ImportModal from "@/components/ImportModal";
import SparkStatusModal from "@/components/SparkStatusModal";
import TimetableModal from "@/components/TimetableModal";
import DeadlinesModal from "@/components/DeadlinesModal";
import ExamPrepModal from "@/components/ExamPrepModal";
import AskBar from "@/components/AskBar";
import { WelcomePage } from "@/components/WelcomePage";
import Toast from "@/components/Toast";

const PAGE_SIZE = 100;
const BUILD_AUTH_REQUIRED = process.env.NEXT_PUBLIC_REQUIRE_AUTH === "true";

export default function Home() {
  // ── Global state ──
  const [chats, setChats] = useState<Chat[]>([]);
  const [globalStats, setGlobalStats] = useState<GlobalStats>({ total_messages: 0, total_chats: 0 });
  const [globalSummary, setGlobalSummary] = useState<string | null>(null);

  const [authRequired, setAuthRequired] = useState(BUILD_AUTH_REQUIRED);
  const [authChecked, setAuthChecked] = useState(BUILD_AUTH_REQUIRED && !isFirebaseConfigured);
  const [authUser, setAuthUser] = useState<User | null>(null);
  const [authAccessGranted, setAuthAccessGranted] = useState(!BUILD_AUTH_REQUIRED);
  const [authMessage, setAuthMessage] = useState<string | null>(
    BUILD_AUTH_REQUIRED && !isFirebaseConfigured
      ? "Configure all NEXT_PUBLIC_FIREBASE_* settings for the Firebase project used by this backend."
      : null,
  );
  const [authSubmitting, setAuthSubmitting] = useState(false);

  // ── Navigation ──
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [currentChat, setCurrentChat] = useState<string | null>(null);
  const [view, setView] = useState<"messages" | "dashboard">("messages");

  // ── In-Chat Search & Filtering ──
  const [isSearching, setIsSearching] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<Message[] | null>(null);
  const [senderFilter, setSenderFilter] = useState<string | null>(null);

  // ── Per-chat data & pagination ──
  const [messages, setMessages] = useState<Message[]>([]);
  const [chatStats, setChatStats] = useState<ChatStats | null>(null);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [searchingView, setSearchingView] = useState(false);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [hasMore, setHasMore] = useState(true);

  // ── AI state ──
  const [aiCards, setAiCards] = useState<AiCardData[]>([]);
  const [aiLoading, setAiLoading] = useState<string | null>(null);
  const [askInput, setAskInput] = useState("");

  // ── Modals ──
  const [modalOpen, setModalOpen] = useState(false);
  const [sparkModalOpen, setSparkModalOpen] = useState(false);
  const [timetableModalOpen, setTimetableModalOpen] = useState(false);
  const [deadlinesModalOpen, setDeadlinesModalOpen] = useState(false);
  const [examPrepModalOpen, setExamPrepModalOpen] = useState(false);

  // ── Toast ──
  const [toasts, setToasts] = useState<ToastData[]>([]);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const skipNextScrollRef = useRef(false);
  const api = useApi();

  // Probe /api/auth/me on startup even when NEXT_PUBLIC_REQUIRE_AUTH wasn't baked in
  useEffect(() => {
    if (authRequired) return;
    let cancelled = false;
    api
      .validateSession()
      .then(() => {
        if (cancelled) return;
        setAuthChecked(true);
        setAuthAccessGranted(true);
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
          setAuthRequired(true);
          setAuthAccessGranted(false);
          if (!isFirebaseConfigured) {
            setAuthChecked(true);
            setAuthMessage(
              "Configure all NEXT_PUBLIC_FIREBASE_* settings for the Firebase project used by this backend.",
            );
          }
          return;
        }
        setAuthChecked(true);
      });
    return () => {
      cancelled = true;
    };
  }, [authRequired, api]);

  useEffect(() => {
    if (!authRequired || !isFirebaseConfigured) return;
    return onAuthStateChanged(auth, (user) => {
      setAuthUser(user);
      setAuthAccessGranted(false);
      setAuthChecked(true);
      setAuthMessage(null);
    });
  }, [authRequired]);

  useEffect(() => {
    if (!authRequired || !authChecked || !authUser || !isFirebaseConfigured) return;
    let cancelled = false;
    api
      .validateSession()
      .then((session) => {
        if (cancelled) return;
        if (!session.authenticated) {
          setAuthAccessGranted(false);
          setAuthMessage("The backend did not validate this Firebase session.");
          return;
        }
        setAuthAccessGranted(true);
        setAuthMessage(null);
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setAuthAccessGranted(false);
        setAuthMessage(error instanceof Error ? error.message : "Unable to verify API access.");
      });
    return () => {
      cancelled = true;
    };
  }, [authRequired, authChecked, authUser, api]);

  // ── Toast helper ──
  const showToast = useCallback((message: string, type: ToastData["type"]) => {
    setToasts((prev) => [...prev, { id: crypto.randomUUID(), message, type }]);
  }, []);

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const handleSignIn = async () => {
    setAuthSubmitting(true);
    setAuthMessage(null);
    try {
      await signInWithPopup(auth, new GoogleAuthProvider());
    } catch (error: unknown) {
      setAuthMessage(error instanceof Error ? error.message : "Google sign-in failed.");
    } finally {
      setAuthSubmitting(false);
    }
  };

  const handleSignOut = async () => {
    try {
      await signOut(auth);
      setAuthAccessGranted(false);
    } catch (error: unknown) {
      setAuthMessage(error instanceof Error ? error.message : "Sign-out failed.");
    }
  };

  // ── Initial data load ──
  useEffect(() => {
    if (!authChecked || (authRequired && !authAccessGranted)) return;
    let cancelled = false;
    Promise.all([api.loadChats(), api.loadStats()])
      .then(([c, s]) => {
        if (cancelled) return;
        setChats(c);
        setGlobalStats(s);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        showToast(e instanceof Error ? e.message : "Failed to load chats", "error");
      });
    api
      .loadGlobalSummary()
      .then((summary) => {
        if (!cancelled) setGlobalSummary(summary);
      })
      .catch((e: unknown) => {
        if (!cancelled) {
          setGlobalSummary(`Error: ${e instanceof Error ? e.message : "Failed to load summary"}`);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [authChecked, authRequired, authAccessGranted, api, showToast]);

  // ── Scroll to bottom on new content (skipping Load Earlier prepends and search mode) ──
  useEffect(() => {
    if (skipNextScrollRef.current) {
      skipNextScrollRef.current = false;
      return;
    }
    if (!isSearching && !searchResults) {
      messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, aiCards, aiLoading, isSearching, searchResults]);

  const activeKey = currentChat ? `${currentChat}:${view}` : null;
  const loadingView = searchingView || (activeKey !== null && loadedKey !== activeKey);

  // ── Load data when chat or view changes ──
  useEffect(() => {
    if (!currentChat || !activeKey) return;
    let cancelled = false;

    if (view === "messages") {
      api
        .loadMessages(currentChat, PAGE_SIZE, 0)
        .then((msgs) => {
          if (cancelled) return;
          setMessages(msgs);
          setHasMore(msgs.length === PAGE_SIZE);
        })
        .catch((e: unknown) => {
          if (!cancelled) {
            showToast(e instanceof Error ? e.message : "Failed to load messages", "error");
          }
        })
        .finally(() => {
          if (!cancelled) setLoadedKey(activeKey);
        });
    } else {
      api
        .loadChatStats(currentChat)
        .then((stats) => {
          if (!cancelled) setChatStats(stats);
        })
        .catch((e: unknown) => {
          if (!cancelled) {
            showToast(e instanceof Error ? e.message : "Failed to load chat stats", "error");
          }
        })
        .finally(() => {
          if (!cancelled) setLoadedKey(activeKey);
        });
    }

    return () => {
      cancelled = true;
    };
  }, [currentChat, view, activeKey, api, showToast]);

  // ── Pagination: Load earlier messages ──
  const handleLoadEarlier = async () => {
    if (!currentChat || loadingEarlier) return;
    setLoadingEarlier(true);
    try {
      const older = await api.loadMessages(currentChat, PAGE_SIZE, messages.length);
      if (older.length < PAGE_SIZE) {
        setHasMore(false);
      }
      skipNextScrollRef.current = true;
      setMessages((prev) => [...older, ...prev]);
    } catch {
      showToast("Failed to load earlier messages", "error");
    } finally {
      setLoadingEarlier(false);
    }
  };

  // ── In-Chat Message Search ──
  const handleSearchSubmit = async () => {
    const q = searchQuery.trim();
    if (!q || !currentChat) {
      setSearchResults(null);
      return;
    }
    setSearchingView(true);
    try {
      const results = await api.searchMessages(currentChat, q);
      setSearchResults(results);
    } catch {
      showToast("Message search failed", "error");
    } finally {
      setSearchingView(false);
    }
  };

  // ── Delete Chat ──
  const handleDeleteChat = async () => {
    if (!currentChat) return;
    const confirmed = window.confirm(`Are you sure you want to delete all messages in "${currentChat}"?`);
    if (!confirmed) return;

    try {
      await api.deleteChat(currentChat);
      showToast(`Deleted chat "${currentChat}"`, "success");
      setCurrentChat(null);
      Promise.all([api.loadChats(), api.loadStats()])
        .then(([c, s]) => {
          setChats(c);
          setGlobalStats(s);
        })
        .catch(() => {});
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Failed to delete chat";
      showToast(msg, "error");
    }
  };

  // ── Export Chat as Markdown ──
  const handleExport = () => {
    if (!currentChat || messages.length === 0) {
      showToast("No messages to export", "info");
      return;
    }
    const lines = [
      `# Chat Transcript: ${currentChat}`,
      `*Exported from ChatLens on ${new Date().toISOString()}*`,
      "",
      "---",
      "",
    ];
    for (const m of messages) {
      lines.push(`**${m.sender}** (${m.timestamp}):\n${m.text}\n`);
    }
    const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${currentChat.replace(/[^a-zA-Z0-9_-]/g, "_")}_transcript.md`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("Transcript exported to Markdown", "success");
  };

  // ── Export Chat as JSON / CSV via Backend API ──
  const handleExportFormat = async (format: "json" | "csv") => {
    if (!currentChat) {
      showToast("No chat selected to export", "info");
      return;
    }
    try {
      const blob = await api.exportChat(currentChat, format);
      const downloadUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = downloadUrl;
      a.download = `${currentChat.replace(/[^a-zA-Z0-9_-]/g, "_")}_export.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(downloadUrl), 0);
      showToast(`Chat export downloaded as ${format.toUpperCase()}`, "success");
    } catch (error: unknown) {
      showToast(error instanceof Error ? error.message : "Chat export failed", "error");
    }
  };

  // ── AI actions ──
  const handleInsight = async (type: string) => {
    if (!currentChat) return;
    setAiLoading(`Analyzing ${type.replace("_", " ")}...`);
    try {
      const data = await api.runInsight(currentChat, type);
      setAiCards((prev) => [
        ...prev,
        { label: `Insight: ${type.replace("_", " ").toUpperCase()}`, body: data.insight || data.error || "" },
      ]);
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Unknown error";
      setAiCards((prev) => [...prev, { label: "Error", body: msg }]);
    } finally {
      setAiLoading(null);
    }
  };

  const handleAnalyze = async () => {
    if (!currentChat) return;
    setAiLoading("Running full analysis...");
    try {
      const data = await api.runFullAnalysis(currentChat);
      if (data.error) {
        setAiCards((prev) => [...prev, { label: "Error", body: data.error }]);
      } else {
        const sections = ["summary", "sentiment", "topics", "relationships", "timeline"];
        const body = sections
          .filter((s) => data[s])
          .map((s) => `### ${s.charAt(0).toUpperCase() + s.slice(1)}\n${data[s]}`)
          .join("\n\n");
        setAiCards((prev) => [...prev, { label: "Full Analysis", body }]);
      }
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Unknown error";
      setAiCards((prev) => [...prev, { label: "Error", body: msg }]);
    } finally {
      setAiLoading(null);
    }
  };

  const handleAsk = async () => {
    const q = askInput.trim();
    if (!q) return;
    setAskInput("");
    setAiCards((prev) => [...prev, { label: "You", body: q }]);
    setAiLoading("Thinking with semantic retrieval...");
    try {
      const answer = await api.askQuestion(q, currentChat);
      setAiCards((prev) => [...prev, { label: "Answer", body: answer }]);
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Unknown error";
      setAiCards((prev) => [...prev, { label: "Error", body: msg }]);
    } finally {
      setAiLoading(null);
    }
  };

  const handleSelectChat = (name: string) => {
    setCurrentChat(name);
    setView("messages");
    setAiCards([]);
    setIsSearching(false);
    setSearchQuery("");
    setSearchResults(null);
    setSenderFilter(null);
    setHasMore(true);
  };

  const handleFilterSender = (sender: string) => {
    setSenderFilter((prev) => (prev === sender ? null : sender));
    setView("messages");
  };

  const handleImportComplete = () => {
    Promise.all([api.loadChats(), api.loadStats()])
      .then(([c, s]) => {
        setChats(c);
        setGlobalStats(s);
      })
      .catch((e: unknown) => {
        showToast(e instanceof Error ? e.message : "Failed to refresh chats", "error");
      });
  };

  let displayedMessages = searchResults ?? messages;
  if (senderFilter) {
    displayedMessages = displayedMessages.filter(
      (m) => m.sender.toLowerCase() === senderFilter.toLowerCase()
    );
  }

  if (authRequired && (!authChecked || !authAccessGranted)) {
    const verifying = !authChecked;
    const signedInButDenied = Boolean(authUser && authChecked);
    return (
      <main className="flex min-h-dvh items-center justify-center bg-brand-bg p-6 text-brand-text">
        <section className="w-full max-w-md rounded-2xl border border-brand-border bg-brand-card p-8 shadow-2xl">
          <div className="mb-6 flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-brand-accent/15 text-brand-accent">
              <Search size={23} />
            </div>
            <div>
              <h1 className="text-2xl font-semibold">ChatLens</h1>
              <p className="text-sm text-brand-text-dim">Private chat analysis</p>
            </div>
          </div>
          <h2 className="mb-2 text-lg font-semibold">
            {verifying ? "Verifying your session" : signedInButDenied ? "Access not granted" : "Sign in to continue"}
          </h2>
          <p className="mb-5 text-sm leading-6 text-brand-text-dim">
            {verifying
              ? "Checking your Firebase session and access permissions."
              : signedInButDenied
                ? "Use an account listed in CHATLENS_ALLOWED_EMAILS, then switch to that account."
                : "Sign in with the Google account authorized for this ChatLens instance."}
          </p>
          {authMessage && (
            <p role="alert" className="mb-5 rounded-lg border border-red-400/30 bg-red-400/10 p-3 text-sm text-red-200">
              {authMessage}
            </p>
          )}
          {!verifying && (
            <div className="flex gap-3">
              {!signedInButDenied ? (
                <button
                  type="button"
                  onClick={() => void handleSignIn()}
                  disabled={authSubmitting || !isFirebaseConfigured}
                  className="flex-1 rounded-lg bg-brand-accent px-4 py-3 font-semibold text-brand-bg disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {authSubmitting ? "Signing in…" : "Sign in with Google"}
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => void handleSignOut()}
                  className="flex-1 rounded-lg border border-brand-border px-4 py-3 font-semibold"
                >
                  Sign out / switch account
                </button>
              )}
            </div>
          )}
        </section>
      </main>
    );
  }

  return (
    <div className="flex w-full h-dvh overflow-hidden text-[15px]">
      {/* Mobile sidebar toggle */}
      <button
        type="button"
        className="md:hidden fixed top-3 left-3 z-50 w-9 h-9 flex items-center justify-center rounded-brand-sm border border-brand-border bg-brand-card text-brand-text backdrop-blur-md spring-click"
        onClick={() => setSidebarOpen(!sidebarOpen)}
        aria-label="Toggle sidebar"
      >
        {sidebarOpen ? <X size={20} /> : <Menu size={20} />}
      </button>

      <Sidebar
        chats={chats}
        currentChat={currentChat}
        globalStats={globalStats}
        sidebarOpen={sidebarOpen}
        onSelectChat={handleSelectChat}
        onImportClick={() => setModalOpen(true)}
        onSparkClick={() => setSparkModalOpen(true)}
        onTimetableClick={() => setTimetableModalOpen(true)}
        onDeadlinesClick={() => setDeadlinesModalOpen(true)}
        onExamPrepClick={() => setExamPrepModalOpen(true)}
        onCloseMobile={() => setSidebarOpen(false)}
        authEmail={authRequired && authUser ? (authUser.email ?? "Signed in") : null}
        onSignOut={authRequired && authUser ? () => void handleSignOut() : undefined}
      />

      {/* Mobile sidebar backdrop overlay */}
      {sidebarOpen && (
        <div
          className="md:hidden fixed inset-0 bg-black/60 backdrop-blur-sm z-30 transition-opacity"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      <main className="flex-1 flex flex-col min-w-0 bg-brand-bg relative">
        {currentChat ? (
          <>
            <ChatHeader
              chatName={currentChat}
              view={view}
              onViewChange={setView}
              onInsight={handleInsight}
              onAnalyze={handleAnalyze}
              aiLoading={!!aiLoading}
              onToggleSearch={() => {
                setIsSearching(!isSearching);
                if (isSearching) {
                  setSearchResults(null);
                  setSearchQuery("");
                }
              }}
              isSearching={isSearching}
              onExport={handleExport}
              onExportJson={() => void handleExportFormat("json")}
              onExportCsv={() => void handleExportFormat("csv")}
              onDeleteChat={() => void handleDeleteChat()}
              senderFilter={senderFilter}
              onClearSenderFilter={() => setSenderFilter(null)}
            />

            {/* In-chat search banner */}
            {isSearching && view === "messages" && (
              <div className="p-3 px-6 bg-brand-card border-b border-brand-border flex items-center gap-2 animate-fade-in">
                <Search size={14} className="text-brand-accent shrink-0" />
                <input
                  type="text"
                  placeholder="Filter messages in this chat (press Enter)..."
                  aria-label="Filter messages in this chat"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && void handleSearchSubmit()}
                  className="flex-1 bg-transparent border-none text-[0.82rem] text-brand-text outline-none placeholder-brand-text-dim"
                  autoFocus
                />
                {searchResults && (
                  <button
                    type="button"
                    onClick={() => {
                      setSearchResults(null);
                      setSearchQuery("");
                    }}
                    aria-label="Clear filter results"
                    className="text-[0.7rem] text-brand-text-dim hover:text-brand-text px-2 py-0.5 rounded border border-brand-border"
                  >
                    Clear Filter ({searchResults.length} found)
                  </button>
                )}
              </div>
            )}

            <div className="flex-1 overflow-y-auto">
              {view === "messages" ? (
                <MessageList
                  messages={displayedMessages}
                  loading={loadingView}
                  aiCards={aiCards}
                  aiLoading={aiLoading}
                  messagesEndRef={messagesEndRef}
                  onLoadEarlier={() => void handleLoadEarlier()}
                  hasMore={hasMore && !searchResults}
                  loadingEarlier={loadingEarlier}
                  searchQuery={searchResults ? searchQuery : undefined}
                  currentUserName={authUser?.displayName || authUser?.email?.split("@")[0] || null}
                />
              ) : (
                <Dashboard
                  chatStats={chatStats}
                  loading={loadingView}
                  onFilterSender={handleFilterSender}
                />
              )}
            </div>

            {view === "messages" && (
              <AskBar
                value={askInput}
                onChange={setAskInput}
                onAsk={() => void handleAsk()}
                disabled={!!aiLoading}
              />
            )}
          </>
        ) : (
          <WelcomePage
            globalSummary={globalSummary}
            onImportClick={() => setModalOpen(true)}
            onOpenTimetable={() => setTimetableModalOpen(true)}
            onOpenDeadlines={() => setDeadlinesModalOpen(true)}
            onOpenStatus={() => setSparkModalOpen(true)}
            onOpenExamPrep={() => setExamPrepModalOpen(true)}
          />
        )}
      </main>

      <ImportModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        onImportComplete={handleImportComplete}
        onToast={showToast}
        api={api}
      />

      <SparkStatusModal
        open={sparkModalOpen}
        onClose={() => setSparkModalOpen(false)}
        onRefresh={api.getSparkStatus}
      />

      <TimetableModal
        open={timetableModalOpen}
        onClose={() => setTimetableModalOpen(false)}
        onToast={showToast}
      />

      <DeadlinesModal
        open={deadlinesModalOpen}
        onClose={() => setDeadlinesModalOpen(false)}
        onToast={showToast}
      />

      <ExamPrepModal
        isOpen={examPrepModalOpen}
        onClose={() => setExamPrepModalOpen(false)}
      />

      <Toast toasts={toasts} onDismiss={dismissToast} />
    </div>
  );
}

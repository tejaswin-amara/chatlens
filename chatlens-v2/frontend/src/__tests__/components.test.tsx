import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import AskBar from "../components/AskBar";
import ChatHeader from "../components/ChatHeader";
import { MessageList } from "../components/MessageList";
import Toast from "../components/Toast";
import { WelcomePage } from "../components/WelcomePage";
import { AiCard } from "../components/AiCard";
import { FormatAi } from "../components/FormatAi";
import Sidebar from "../components/Sidebar";
import { Dashboard } from "../components/Dashboard";
import ImportModal from "../components/ImportModal";
import SparkStatusModal from "../components/SparkStatusModal";
import TimetableModal from "../components/TimetableModal";
import DeadlinesModal from "../components/DeadlinesModal";
import ExamPrepModal from "../components/ExamPrepModal";
import { cleanSenderName } from "../types";
import type { ChatStats } from "../types";
import { ApiError, useApi } from "../hooks/useApi";

const capturedBarProps: Array<{ data: { datasets: Array<{ data: number[] }> }; options: { scales: { x: { ticks: { color: string } } } } }> = [];

// Mock chart.js / react-chartjs-2 for Node SSR test environment
vi.mock("react-chartjs-2", () => ({
  Bar: (props: { data: { datasets: Array<{ data: number[] }> }; options: { scales: { x: { ticks: { color: string } } } } }) => {
    capturedBarProps.push(props);
    return <div data-testid="mock-bar-chart">Mock Bar Chart</div>;
  },
}));

vi.mock("@/lib/firebase", () => ({
  auth: { currentUser: null as null | { getIdToken: () => Promise<string> } },
  isFirebaseConfigured: true,
}));

function runHook<T>(hookFn: () => T): T {
  let result!: T;
  function Harness() {
    result = hookFn();
    return null;
  }
  renderToStaticMarkup(<Harness />);
  return result;
}

describe("Frontend Component & Hook Suite", () => {
  beforeEach(() => {
    capturedBarProps.length = 0;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  describe("types.cleanSenderName", () => {
    it("strips leading phone numbers or roll prefixes without hardcoded PII overrides", () => {
      expect(cleanSenderName("9900112233 Alice")).toBe("Alice");
      expect(cleanSenderName("+91 9876543210 Bob")).toBe("Bob");
      expect(cleanSenderName("   Jane Doe  ")).toBe("Jane Doe");
      expect(cleanSenderName("12345")).toBe("12345");
    });
  });

  describe("useApi hook", () => {
    it("propagates HTTP errors as ApiError instead of swallowing them", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue({
          ok: false,
          status: 401,
          statusText: "Unauthorized",
          json: async () => ({ detail: "Authentication required" }),
        }),
      );

      const api = runHook(() => useApi());
      await expect(api.validateSession()).rejects.toMatchObject({
        name: "ApiError",
        status: 401,
        message: "Authentication required",
      });
      await expect(api.loadChats()).rejects.toBeInstanceOf(ApiError);
      await expect(api.loadStats()).rejects.toBeInstanceOf(ApiError);
      await expect(api.loadMessages("Group A")).rejects.toBeInstanceOf(ApiError);
      await expect(api.searchMessages("Group A", "hi")).rejects.toBeInstanceOf(ApiError);
      await expect(api.loadChatStats("Group A")).rejects.toBeInstanceOf(ApiError);
      await expect(api.getSparkStatus()).rejects.toBeInstanceOf(ApiError);
      await expect(api.loadTodayTimetable()).rejects.toBeInstanceOf(ApiError);
      await expect(api.loadDeadlines()).rejects.toBeInstanceOf(ApiError);
    });

    it("routes exportChat through fetchWithAuth and encodes chat name", async () => {
      const mockBlob = new Blob(["id,text\n"], { type: "text/csv" });
      const fetchMock = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        blob: async () => mockBlob,
      });
      vi.stubGlobal("fetch", fetchMock);

      const api = runHook(() => useApi());
      const blob = await api.exportChat("CS Study/Group", "csv");
      expect(blob).toBe(mockBlob);
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("/api/chats/CS%20Study%2FGroup/export?format=csv"),
        expect.objectContaining({ headers: expect.any(Headers) }),
      );
    });
  });

  describe("AskBar", () => {
    it("renders input and send button with correct aria-labels and states", () => {
      const html = renderToStaticMarkup(
        <AskBar value="What was the homework?" onChange={vi.fn()} onAsk={vi.fn()} disabled={false} />
      );
      expect(html).toContain('aria-label="Ask a question about your chats"');
      expect(html).toContain('aria-label="Send question"');
      expect(html).toContain('value="What was the homework?"');
      expect(html).not.toMatch(/<button[^>]*\sdisabled[=>\s]/);
    });

    it("renders disabled button when value is empty", () => {
      const html = renderToStaticMarkup(
        <AskBar value="" onChange={vi.fn()} onAsk={vi.fn()} disabled={false} />
      );
      expect(html).toMatch(/<button[^>]*\sdisabled/);
    });
  });

  describe("ChatHeader", () => {
    it("renders chat title, semantic tablist, and action buttons", () => {
      const html = renderToStaticMarkup(
        <ChatHeader
          chatName="CSE-2026 Study Group"
          view="messages"
          onViewChange={vi.fn()}
          onInsight={vi.fn()}
          onAnalyze={vi.fn()}
          aiLoading={false}
          onToggleSearch={vi.fn()}
          isSearching={false}
          onExport={vi.fn()}
          onExportJson={vi.fn()}
          onExportCsv={vi.fn()}
          onDeleteChat={vi.fn()}
          senderFilter="Bob"
          onClearSenderFilter={vi.fn()}
        />
      );

      expect(html).toContain("CSE-2026 Study Group");
      expect(html).toContain('role="tablist"');
      expect(html).toContain('role="tab"');
      expect(html).toContain('aria-selected="true"');
      expect(html).toContain('aria-selected="false"');
      expect(html).toContain("Sender:");
      expect(html).toContain("Bob");
      expect(html).toContain('aria-label="Clear sender filter"');
      expect(html).toContain('aria-label="Search messages"');
      expect(html).toContain('aria-label="Export chat transcript (Markdown)"');
      expect(html).toContain('aria-label="Export chat as JSON"');
      expect(html).toContain('aria-label="Export chat as CSV"');
      expect(html).toContain('aria-label="Delete chat"');
      expect(html).toContain("Dynamics");
      expect(html).toContain("Full Analysis");
    });
  });

  describe("MessageList", () => {
    it("renders skeleton placeholders when loading", () => {
      const ref = React.createRef<HTMLDivElement>();
      const html = renderToStaticMarkup(
        <MessageList
          messages={[]}
          loading={true}
          aiCards={[]}
          aiLoading={null}
          messagesEndRef={ref}
        />
      );
      expect(html).toContain("motion-safe:animate-pulse");
    });

    it("renders empty state message when list is empty", () => {
      const ref = React.createRef<HTMLDivElement>();
      const html = renderToStaticMarkup(
        <MessageList
          messages={[]}
          loading={false}
          aiCards={[]}
          aiLoading={null}
          messagesEndRef={ref}
        />
      );
      expect(html).toContain("No messages in this chat.");
    });

    it("renders IST timestamps, handles invalid dates safely, and aligns using currentUserName", () => {
      const ref = React.createRef<HTMLDivElement>();
      const msgs = [
        { sender: "Alice", text: "Hello there!", timestamp: "2026-10-15T10:00:00Z" },
        { sender: "Bob", text: "Hi Alice!", timestamp: "2026-10-15T10:05:00Z" },
        { sender: "Alice", text: "Bad ts", timestamp: "not-a-date" },
      ];
      const html = renderToStaticMarkup(
        <MessageList
          messages={msgs}
          loading={false}
          aiCards={[]}
          aiLoading={null}
          messagesEndRef={ref}
          currentUserName="Bob"
        />
      );
      expect(html).toContain("Alice");
      expect(html).toContain("Hello there!");
      expect(html).toContain("Bob");
      expect(html).toContain("Hi Alice!");
      // 10:00Z == 3:30 PM IST
      expect(html).toContain("3:30 PM");
      expect(html).not.toContain("Invalid Date");
    });
  });

  describe("Sidebar", () => {
    it("renders button chat items, caps stagger delay, and renders sign-out footer", () => {
      const chats = Array.from({ length: 14 }, (_, idx) => ({
        name: `Group ${idx + 1}`,
        platform: idx % 2 === 0 ? "whatsapp" : "telegram",
        message_count: 10 + idx,
      }));
      const stats = { total_messages: 200, total_chats: 14 };
      const html = renderToStaticMarkup(
        <Sidebar
          chats={chats}
          currentChat="Group 1"
          globalStats={stats}
          sidebarOpen={true}
          onSelectChat={vi.fn()}
          onImportClick={vi.fn()}
          onSparkClick={vi.fn()}
          onCloseMobile={vi.fn()}
          authEmail="student@example.edu"
          onSignOut={vi.fn()}
        />
      );

      expect(html).toContain("ChatLens");
      expect(html).toContain("200 messages · 14 chats");
      expect(html).toContain('aria-label="Search chats"');
      expect(html).toContain("WA");
      expect(html).toContain("TG");
      // Stagger delay is capped at 10 * 50 = 500ms
      expect(html).toContain("animation-delay:500ms");
      expect(html).not.toContain("animation-delay:650ms");
      expect(html).toContain("student@example.edu");
      expect(html).toContain("Sign out");
    });
  });

  describe("Dashboard", () => {
    it("renders loading skeleton cards when loading", () => {
      const html = renderToStaticMarkup(
        <Dashboard chatStats={null} loading={true} onFilterSender={vi.fn()} />
      );
      expect(html).toContain("motion-safe:animate-pulse");
    });

    it("maps backend 0..6 activity_by_day keys and uses AA-contrast chart ticks", () => {
      const sampleStats: ChatStats = {
        total_messages: 1000,
        total_words: 8500,
        awards: { "Night Owl": "Charlie" },
        top_senders: [
          { name: "Alice", count: 600 },
          { name: "Bob", count: 400 },
        ],
        activity_by_hour: { "10": 200, "14": 500 },
        activity_by_day: { "0": 300, "4": 700 },
      };

      const html = renderToStaticMarkup(
        <Dashboard chatStats={sampleStats} loading={false} onFilterSender={vi.fn()} />
      );

      expect(html).toContain("1,000");
      expect(html).toContain("8,500");
      expect(html).toContain("Night Owl");
      expect(html).toContain("Charlie");
      expect(html).toContain('aria-label="Filter messages by Alice"');
      expect(html).toContain('aria-label="Filter messages by Bob"');
      expect(capturedBarProps).toHaveLength(2);
      expect(capturedBarProps[1].data.datasets[0].data).toEqual([300, 0, 0, 0, 700, 0, 0]);
      expect(capturedBarProps[1].options.scales.x.ticks.color).toBe("#a1a1aa");
    });
  });

  describe("Native Dialog Modals", () => {
    const api = {
      uploadFile: vi.fn(),
      getTaskStatus: vi.fn(),
      checkTelegramStatus: vi.fn(),
      sendTelegramCode: vi.fn(),
      verifyTelegramCode: vi.fn(),
      syncTelegramLive: vi.fn(),
    };

    it("ImportModal returns null when closed and renders native dialog + tablist + .zip support when open", () => {
      expect(
        renderToStaticMarkup(
          <ImportModal open={false} onClose={vi.fn()} onImportComplete={vi.fn()} onToast={vi.fn()} api={api} />
        )
      ).toBe("");

      const html = renderToStaticMarkup(
        <ImportModal open={true} onClose={vi.fn()} onImportComplete={vi.fn()} onToast={vi.fn()} api={api} />
      );
      expect(html).toContain("<dialog");
      expect(html).not.toContain('role="dialog"');
      expect(html).not.toContain("aria-modal");
      expect(html).toContain('role="tablist"');
      expect(html).toContain('aria-selected="true"');
      expect(html).toContain('accept=".txt,.json,.zip"');
      expect(html).toContain('aria-label="Close dialog"');
      expect(html).toContain("Click or drag file here");
    });

    it("SparkStatusModal renders native dialog and returns null when closed", () => {
      expect(
        renderToStaticMarkup(<SparkStatusModal open={false} onClose={vi.fn()} onRefresh={vi.fn()} />)
      ).toBe("");

      const html = renderToStaticMarkup(
        <SparkStatusModal open={true} onClose={vi.fn()} onRefresh={vi.fn()} />
      );
      expect(html).toContain("<dialog");
      expect(html).toContain("SPARK Personal Assistant Daemon");
      expect(html).toContain('aria-label="Refresh status"');
      expect(html).toContain('aria-label="Close dialog"');
    });

    it("TimetableModal supports P1..P13, associated labels, contrast button, and no T04 default", () => {
      const html = renderToStaticMarkup(
        <TimetableModal open={true} onClose={vi.fn()} onToast={vi.fn()} />
      );
      expect(html).toContain("<dialog");
      expect(html).toContain("Period 13");
      expect(html).toContain('for="tt-period"');
      expect(html).toContain('text-brand-bg');
      expect(html).not.toContain('value="25CS3112E"');
      expect(html).toContain('aria-label="Close dialog"');
    });

    it("DeadlinesModal renders native dialog with accessible briefing controls", () => {
      const html = renderToStaticMarkup(
        <DeadlinesModal open={true} onClose={vi.fn()} onToast={vi.fn()} />
      );
      expect(html).toContain("<dialog");
      expect(html).toContain("Academic Deadlines &amp; Milestones");
      expect(html).toContain('aria-label="Custom briefing query"');
      expect(html).toContain('aria-label="Close dialog"');
    });

    it("ExamPrepModal renders T05 milestones/courses without T04/Arduino/false sync copy", () => {
      const html = renderToStaticMarkup(
        <ExamPrepModal isOpen={true} onClose={vi.fn()} />
      );
      expect(html).toContain("<dialog");
      expect(html).toContain("Term T05");
      expect(html).toContain("DLAC (25CS3112E)");
      expect(html).toContain("GENAI (25CS2207E)");
      expect(html).toContain('aria-label="Close dialog"');
      expect(html).not.toContain("Oct 2026");
      expect(html).not.toContain("STM32H7");
      expect(html).not.toContain("Synced with Telegram document intelligence");
    });
  });

  describe("Toast", () => {
    it("renders null when toasts array is empty", () => {
      expect(renderToStaticMarkup(<Toast toasts={[]} onDismiss={vi.fn()} />)).toBe("");
    });

    it("renders toast notifications with message and dismiss button aria-label", () => {
      const toasts = [
        { id: "1", message: "Import completed successfully", type: "success" as const },
        { id: "2", message: "Failed to parse file", type: "error" as const },
      ];
      const html = renderToStaticMarkup(<Toast toasts={toasts} onDismiss={vi.fn()} />);
      expect(html).toContain("Import completed successfully");
      expect(html).toContain("Failed to parse file");
      expect(html).toContain('aria-label="Dismiss notification"');
    });
  });

  describe("WelcomePage & AiCard", () => {
    it("renders WelcomePage with Import CTA, summary, and zero hardcoded personal bot handle", () => {
      const html = renderToStaticMarkup(
        <WelcomePage
          globalSummary="This is a summary of all recent academic chats."
          onImportClick={vi.fn()}
        />
      );
      expect(html).toContain("Welcome to ChatLens");
      expect(html).toContain("Import Chat Data");
      expect(html).toContain("Global Chat Summary");
      expect(html).toContain("This is a summary of all recent academic chats.");
      expect(html).not.toContain("https://t.me/");
    });

    it("renders AiCard with label and markdown formatted body", () => {
      const html = renderToStaticMarkup(
        <AiCard label="Relationship Dynamics" body="**Strong collaboration** observed between members." />
      );
      expect(html).toContain("Relationship Dynamics");
      expect(html).toContain("Strong collaboration");
    });
  });

  describe("FormatAi", () => {
    it("renders bold, italic, lists, fenced/inline code, and safe links while stripping unsafe schemes", () => {
      const markdown = [
        "- Point 1: **important** and `inline()`",
        "1. Ordered [Docs](https://example.com) and [Bad](javascript:alert(1))",
        "```ts",
        "const x = 1;",
        "```",
      ].join("\n");
      const html = renderToStaticMarkup(<FormatAi text={markdown} />);
      expect(html).toContain("<strong>important</strong>");
      expect(html).toContain("<code");
      expect(html).toContain("inline()");
      expect(html).toContain("<ol");
      expect(html).toContain('href="https://example.com"');
      expect(html).not.toContain("javascript:alert(1)");
      expect(html).toContain("<pre");
      expect(html).toContain("const x = 1;");
    });
  });
});

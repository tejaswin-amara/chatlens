"use client";

import clsx from "clsx";
import type { Message } from "@/types";
import { cleanSenderName } from "@/types";
import { AiCard } from "@/components/AiCard";

interface MessageListProps {
  messages: Message[];
  loading: boolean;
  aiCards: { label: string; body: string }[];
  aiLoading: string | null;
  messagesEndRef: React.RefObject<HTMLDivElement | null>;
  onLoadEarlier?: () => void;
  hasMore?: boolean;
  loadingEarlier?: boolean;
  searchQuery?: string;
  currentUserName?: string | null;
}

const SKELETON_WIDTHS = ["w-3/4", "w-2/3", "w-1/2", "w-2/3", "w-3/4", "w-1/2"];
const IST_TZ = "Asia/Kolkata";

function parseTimestamp(ts: string): Date | null {
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? null : d;
}

function formatDate(ts: string) {
  const d = parseTimestamp(ts);
  if (!d) return ts || "Unknown date";
  return d.toLocaleDateString("en-US", {
    timeZone: IST_TZ,
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

function formatTime(ts: string) {
  const d = parseTimestamp(ts);
  if (!d) return "";
  return d.toLocaleTimeString("en-US", {
    timeZone: IST_TZ,
    hour: "numeric",
    minute: "2-digit",
  });
}

function istDayKey(d: Date): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: IST_TZ,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(d);
}

function isSameDay(a: string, b: string) {
  const da = parseTimestamp(a);
  const db = parseTimestamp(b);
  if (!da || !db) return false;
  return istDayKey(da) === istDayKey(db);
}

function isGrouped(prev: Message, curr: Message) {
  if (prev.sender !== curr.sender) return false;
  const pa = parseTimestamp(prev.timestamp);
  const pb = parseTimestamp(curr.timestamp);
  if (!pa || !pb) return false;
  return Math.abs(pb.getTime() - pa.getTime()) < 2 * 60 * 1000;
}

export function MessageList({
  messages,
  loading,
  aiCards,
  aiLoading,
  messagesEndRef,
  onLoadEarlier,
  hasMore,
  loadingEarlier,
  searchQuery,
  currentUserName,
}: MessageListProps) {
  if (loading) {
    return (
      <div className="flex flex-col gap-3 p-4">
        {SKELETON_WIDTHS.map((w, i) => (
          <div
            key={i}
            className={clsx(
              "rounded-brand p-4 bg-brand-border/50 motion-safe:animate-pulse",
              w,
              i % 2 === 0 ? "self-start" : "self-end"
            )}
          >
            <div className="h-2.5 w-16 bg-white/10 rounded mb-2" />
            <div className="h-2 w-full bg-white/10 rounded mb-1.5" />
            <div className="h-2 w-4/5 bg-white/10 rounded" />
          </div>
        ))}
      </div>
    );
  }

  const normalizedMe = currentUserName?.trim().toLowerCase() || "";
  const hasUser = normalizedMe
    ? messages.some((msg) => msg.sender.toLowerCase().includes(normalizedMe))
    : false;
  const firstSender = messages.length > 0 ? messages[0].sender : null;

  return (
    <div className="flex flex-col gap-0.5 p-4">
      {hasMore && onLoadEarlier && (
        <div className="flex justify-center mb-4">
          <button
            type="button"
            onClick={onLoadEarlier}
            disabled={loadingEarlier}
            className="px-4 py-1.5 rounded-full border border-brand-border bg-brand-card hover:bg-white/5 text-[0.75rem] text-brand-text-dim hover:text-brand-text transition-colors flex items-center gap-2 disabled:opacity-50 spring-click"
          >
            {loadingEarlier && (
              <div className="w-3 h-3 border-2 border-brand-accent border-t-transparent rounded-full motion-safe:animate-spin" />
            )}
            Load Earlier Messages
          </button>
        </div>
      )}

      {messages.length === 0 && (
        <div className="text-center py-16 text-brand-text-dim text-sm">
          {searchQuery ? `No messages matching "${searchQuery}".` : "No messages in this chat."}
        </div>
      )}

      {messages.map((msg, i) => {
        const prev = i > 0 ? messages[i - 1] : null;
        const showDate = !prev || !isSameDay(prev.timestamp, msg.timestamp);
        const grouped = prev ? isGrouped(prev, msg) : false;

        const isLeft = hasUser
          ? !msg.sender.toLowerCase().includes(normalizedMe)
          : msg.sender === firstSender;

        const itemKey = msg.id ?? `${msg.sender}-${msg.timestamp}-${i}`;
        const formattedTime = formatTime(msg.timestamp);

        return (
          <div key={itemKey} className="animate-fade-in message-item-contain flex flex-col">
            {showDate && (
              <div className="flex items-center gap-3 my-4">
                <div className="flex-1 h-px bg-brand-border" />
                <span className="text-[0.7rem] text-brand-text-dim shrink-0">
                  {formatDate(msg.timestamp)}
                </span>
                <div className="flex-1 h-px bg-brand-border" />
              </div>
            )}
            <div
              className={clsx(
                "flex flex-col max-w-[85%]",
                grouped ? "mt-0.5" : "mt-2",
                isLeft ? "self-start items-start" : "self-end items-end"
              )}
            >
              {!grouped && (
                <span
                  className={clsx(
                    "text-[0.7rem] font-medium mb-0.5 px-1",
                    isLeft ? "text-brand-text-dim" : "text-brand-accent"
                  )}
                >
                  {cleanSenderName(msg.sender)}
                </span>
              )}
              <div
                className={clsx(
                  "rounded-brand-sm px-3 py-2 text-[0.85rem] leading-relaxed border",
                  isLeft
                    ? "bg-brand-card border-brand-border text-brand-text"
                    : "bg-brand-accent/10 border-brand-accent/15 text-brand-text"
                )}
              >
                <span>{msg.text}</span>
                {formattedTime && (
                  <span className="text-[0.6rem] text-brand-text-dim ml-2 whitespace-nowrap">
                    {formattedTime}
                  </span>
                )}
              </div>
            </div>
          </div>
        );
      })}

      {aiCards.map((card, i) => (
        <div key={`ai-${i}`} className="animate-fade-in mt-2">
          <AiCard label={card.label} body={card.body} />
        </div>
      ))}

      {aiLoading && (
        <div className="glass-panel rounded-brand p-5 my-2 animate-fade-in">
          <div className="flex items-center gap-2 mb-3">
            <div className="w-3.5 h-3.5 border-2 border-brand-accent border-t-transparent rounded-full motion-safe:animate-spin" />
            <span className="text-[0.7rem] font-semibold uppercase tracking-wider text-brand-accent">
              {aiLoading}
            </span>
          </div>
          <div className="space-y-2">
            <div className="h-2.5 w-full bg-brand-border/50 rounded motion-safe:animate-pulse" />
            <div className="h-2.5 w-4/5 bg-brand-border/50 rounded motion-safe:animate-pulse" />
            <div className="h-2.5 w-3/5 bg-brand-border/50 rounded motion-safe:animate-pulse" />
          </div>
        </div>
      )}

      <div ref={messagesEndRef} />
    </div>
  );
}

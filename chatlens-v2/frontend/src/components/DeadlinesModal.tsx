"use client";

import React, { useState, useEffect, useCallback } from "react";
import { Clock, Mic, Volume2, Sparkles, RefreshCw, Calendar, CheckSquare } from "lucide-react";
import type { DeadlinesData } from "@/types";
import { useApi } from "@/hooks/useApi";
import ModalDialog from "@/components/ModalDialog";

interface DeadlinesModalProps {
  open: boolean;
  onClose: () => void;
  onToast: (message: string, type: "success" | "error" | "info") => void;
}

export default function DeadlinesModal({ open, onClose, onToast }: DeadlinesModalProps) {
  const api = useApi();
  const [data, setData] = useState<DeadlinesData | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [briefingLoading, setBriefingLoading] = useState(false);
  const [briefingScript, setBriefingScript] = useState<string | null>(null);
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [customQuery, setCustomQuery] = useState("");

  const refreshDeadlines = useCallback(async () => {
    setRefreshing(true);
    try {
      const res = await api.loadDeadlines();
      setData(res);
      setLoadError(null);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to load upcoming deadlines";
      setLoadError(msg);
      onToast(msg, "error");
    } finally {
      setRefreshing(false);
    }
  }, [api, onToast]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    api
      .loadDeadlines()
      .then((res) => {
        if (!cancelled) {
          setData(res);
          setLoadError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          const msg = err instanceof Error ? err.message : "Failed to load upcoming deadlines";
          setLoadError(msg);
          onToast(msg, "error");
        }
      });
    return () => {
      cancelled = true;
      if (typeof window !== "undefined" && "speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }
    };
  }, [open, api, onToast]);

  const handleClose = useCallback(() => {
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    setIsSpeaking(false);
    onClose();
  }, [onClose]);

  const handleSpeak = (text: string) => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) {
      onToast("Speech synthesis is not supported in this browser.", "info");
      return;
    }
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.rate = 1.0;
    utterance.pitch = 1.0;
    utterance.onstart = () => setIsSpeaking(true);
    utterance.onend = () => setIsSpeaking(false);
    utterance.onerror = () => setIsSpeaking(false);
    window.speechSynthesis.speak(utterance);
  };

  const handleSayDeadlines = async (queryText?: string) => {
    setBriefingLoading(true);
    try {
      const script = await api.sayDeadlines(queryText || customQuery || undefined);
      setBriefingScript(script);
      handleSpeak(script);
      onToast("AI Briefing generated!", "success");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to generate briefing";
      onToast(msg, "error");
    } finally {
      setBriefingLoading(false);
    }
  };

  const loading = refreshing || (open && !data && !loadError);

  return (
    <ModalDialog
      open={open}
      onClose={handleClose}
      title="Academic Deadlines & Milestones"
      subtitle="Google Gemini AI Schedule & Assignment Briefing"
      icon={
        <div className="w-8 h-8 rounded-lg bg-indigo-500/10 text-indigo-400 flex items-center justify-center shrink-0">
          <Clock size={18} />
        </div>
      }
      headerActions={
        <button
          type="button"
          onClick={() => void refreshDeadlines()}
          disabled={loading}
          aria-label="Refresh deadlines"
          className="p-1.5 rounded-lg border border-brand-border text-brand-text-dim hover:text-brand-text transition-colors disabled:opacity-50"
        >
          <RefreshCw size={14} className={loading ? "motion-safe:animate-spin" : ""} />
        </button>
      }
      panelClassName="bg-brand-card"
      headerClassName="bg-brand-bg/50"
      bodyClassName="p-6 space-y-6"
    >
      {/* AI Voice Briefing Action Banner */}
      <div className="p-4 rounded-xl bg-gradient-to-r from-indigo-500/10 via-purple-500/10 to-pink-500/10 border border-indigo-500/20">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-brand-text flex items-center gap-1.5">
              <Sparkles size={16} className="text-indigo-400" />
              Say the Deadlines (AI Voice Briefing)
            </h2>
            <p className="text-xs text-brand-text-dim mt-0.5">
              Listen to an energetic, spoken briefing of today&apos;s schedule and upcoming tests.
            </p>
          </div>
          <button
            type="button"
            onClick={() => void handleSayDeadlines()}
            disabled={briefingLoading}
            className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold flex items-center justify-center gap-2 transition-all shadow-lg shadow-indigo-500/20 disabled:opacity-50 shrink-0"
          >
            {briefingLoading ? (
              <>
                <RefreshCw size={14} className="motion-safe:animate-spin" /> Synthesizing...
              </>
            ) : isSpeaking ? (
              <>
                <Volume2 size={14} className="motion-safe:animate-pulse" /> Speaking...
              </>
            ) : (
              <>
                <Mic size={14} /> Say Deadlines
              </>
            )}
          </button>
        </div>

        {/* Custom query input */}
        <div className="mt-3 flex items-center gap-2">
          <input
            type="text"
            aria-label="Custom briefing query"
            value={customQuery}
            onChange={(e) => setCustomQuery(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && void handleSayDeadlines()}
            placeholder="Ask specific briefing (e.g. 'What is due for DLAC and exams?')..."
            className="flex-1 bg-brand-bg/80 border border-brand-border rounded-lg px-3 py-1.5 text-xs text-brand-text placeholder-brand-text-dim outline-none focus:border-indigo-400"
          />
          <button
            type="button"
            onClick={() => void handleSayDeadlines()}
            disabled={briefingLoading || !customQuery.trim()}
            className="px-3 py-1.5 rounded-lg bg-brand-card hover:bg-brand-border border border-brand-border text-xs text-brand-text font-medium disabled:opacity-40 transition-colors"
          >
            Ask
          </button>
        </div>

        {/* Briefing Output Card */}
        {briefingScript && (
          <div className="mt-4 p-3.5 bg-brand-card/90 rounded-lg border border-brand-border/80 animate-fade-in">
            <div className="flex items-center justify-between mb-1.5">
              <span className="text-[0.68rem] font-bold uppercase tracking-wider text-indigo-400 flex items-center gap-1">
                <Volume2 size={12} /> Gemini Audio Script
              </span>
              <button
                type="button"
                onClick={() => handleSpeak(briefingScript)}
                className="text-[0.7rem] text-brand-text-dim hover:text-brand-text underline"
              >
                Replay Voice
              </button>
            </div>
            <p className="text-xs text-brand-text leading-relaxed font-sans italic">
              &ldquo;{briefingScript}&rdquo;
            </p>
          </div>
        )}
      </div>

      {/* Academic Calendar Milestones */}
      <div>
        <h2 className="text-xs font-semibold text-brand-text-dim uppercase tracking-wider mb-3 flex items-center gap-1.5">
          <Calendar size={13} /> Academic Calendar Milestones
        </h2>
        {loading && !data ? (
          <div className="py-4 text-center text-xs text-brand-text-dim">Loading milestones...</div>
        ) : loadError && !data ? (
          <div role="alert" className="p-3 text-center text-xs text-red-300 bg-red-500/10 rounded-lg border border-red-500/30">
            {loadError}
          </div>
        ) : !data?.milestones || data.milestones.length === 0 ? (
          <div className="p-3 text-center text-xs text-brand-text-dim bg-brand-bg/40 rounded-lg border border-brand-border/60">
            No upcoming calendar milestones found.
          </div>
        ) : (
          <div className="space-y-2">
            {data.milestones.map((m, idx) => (
              <div
                key={idx}
                className="p-3 rounded-lg bg-brand-bg/50 border border-brand-border/70 flex items-center justify-between"
              >
                <div>
                  <div className="text-xs font-semibold text-brand-text">{m.title}</div>
                  <div className="text-[0.7rem] text-brand-text-dim">
                    {m.term ? `${m.term} • ` : ""}Date: {m.date}
                  </div>
                </div>
                <span
                  className={`text-[0.68rem] font-semibold px-2 py-0.5 rounded-full ${
                    m.days_remaining <= 3
                      ? "bg-red-500/10 text-red-400 border border-red-500/20"
                      : m.days_remaining <= 10
                        ? "bg-amber-500/10 text-amber-400 border border-amber-500/20"
                        : "bg-indigo-500/10 text-indigo-400 border border-indigo-500/20"
                  }`}
                >
                  {m.days_remaining === 0 ? "Today!" : `in ${m.days_remaining} days`}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Pending Tasks & Assignments */}
      <div>
        <h2 className="text-xs font-semibold text-brand-text-dim uppercase tracking-wider mb-3 flex items-center gap-1.5">
          <CheckSquare size={13} /> Pending Course Assignments
        </h2>
        {!data?.tasks || data.tasks.length === 0 ? (
          <div className="p-3 text-center text-xs text-brand-text-dim bg-brand-bg/40 rounded-lg border border-brand-border/60">
            All tasks and assignments are completed.
          </div>
        ) : (
          <div className="space-y-2">
            {data.tasks.map((task) => (
              <div
                key={task.id}
                className="p-3 rounded-lg bg-brand-bg/50 border border-brand-border/70 flex items-center justify-between"
              >
                <div className="text-xs font-medium text-brand-text">{task.summary}</div>
                <span className="text-[0.68rem] font-semibold px-2 py-0.5 rounded bg-brand-border text-brand-text-dim">
                  {task.status}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </ModalDialog>
  );
}

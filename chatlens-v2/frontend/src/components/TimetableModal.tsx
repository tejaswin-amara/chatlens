"use client";

import React, { useState, useEffect, useCallback } from "react";
import { Calendar, RefreshCw, CheckCircle2, AlertTriangle, XCircle, MapPin } from "lucide-react";
import type { TodayTimetable } from "@/types";
import { useApi } from "@/hooks/useApi";
import ModalDialog from "@/components/ModalDialog";

interface TimetableModalProps {
  open: boolean;
  onClose: () => void;
  onToast: (message: string, type: "success" | "error" | "info") => void;
}

const TIMETABLE_PERIODS = [1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13];

export default function TimetableModal({ open, onClose, onToast }: TimetableModalProps) {
  const api = useApi();
  const [data, setData] = useState<TodayTimetable | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  // Form state
  const [period, setPeriod] = useState<number>(1);
  const [courseCode, setCourseCode] = useState("");
  const [room, setRoom] = useState("");
  const [status, setStatus] = useState<"OVERRIDE" | "CANCELLED">("OVERRIDE");

  const refreshTimetable = useCallback(async () => {
    setRefreshing(true);
    try {
      const res = await api.loadTodayTimetable();
      setData(res);
      setLoadError(null);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to load today's timetable";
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
      .loadTodayTimetable()
      .then((res) => {
        if (!cancelled) {
          setData(res);
          setLoadError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          const msg = err instanceof Error ? err.message : "Failed to load today's timetable";
          setLoadError(msg);
          onToast(msg, "error");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, api, onToast]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (status === "OVERRIDE" && !room.trim()) {
      onToast("Please specify the new room number", "error");
      return;
    }
    setSubmitting(true);
    try {
      const res = await api.submitTimetableOverride({
        period,
        course_code: courseCode.trim(),
        room: status === "OVERRIDE" ? room.trim() : undefined,
        status,
        summary: `Updated via ChatLens Web: P${period} ${courseCode.trim()} -> ${status === "OVERRIDE" ? room.trim() : "CANCELLED"}`,
      });
      if (res.queued && res.inbox_queued === false) {
        onToast(
          res.message || "Override could not be queued (read-only storage).",
          "info",
        );
        return;
      }
      if (res.success) {
        onToast(
          res.queued
            ? `Override queued for daemon sync (P${period} -> ${res.status}).`
            : `Timetable updated! P${period} marked as ${res.status}.`,
          res.queued ? "info" : "success",
        );
        setRoom("");
        void refreshTimetable();
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to record timetable update";
      onToast(msg, "error");
    } finally {
      setSubmitting(false);
    }
  };

  const loading = refreshing || (open && !data && !loadError);

  return (
    <ModalDialog
      open={open}
      onClose={onClose}
      title="Today's Timetable & Room Changes"
      subtitle={`${data?.day ? `${data.day}, ${data.date}` : "Schedule"} • Real-time overrides`}
      icon={
        <div className="w-8 h-8 rounded-lg bg-emerald-500/10 text-emerald-400 flex items-center justify-center shrink-0">
          <Calendar size={18} />
        </div>
      }
      headerActions={
        <button
          type="button"
          onClick={() => void refreshTimetable()}
          disabled={loading}
          aria-label="Refresh timetable"
          className="p-1.5 rounded-lg border border-brand-border text-brand-text-dim hover:text-brand-text transition-colors disabled:opacity-50"
        >
          <RefreshCw size={14} className={loading ? "motion-safe:animate-spin" : ""} />
        </button>
      }
      panelClassName="bg-brand-card"
      headerClassName="bg-brand-bg/50"
      bodyClassName="p-6 space-y-6"
    >
      {/* Slots List */}
      <div>
        <h2 className="text-xs font-semibold text-brand-text-dim uppercase tracking-wider mb-3">
          Scheduled Periods
        </h2>
        {loading && !data ? (
          <div className="py-8 text-center text-xs text-brand-text-dim">Loading schedule...</div>
        ) : loadError && !data ? (
          <div role="alert" className="p-4 rounded-lg bg-red-500/10 border border-red-500/30 text-center text-xs text-red-300">
            {loadError}
          </div>
        ) : !data?.slots || data.slots.length === 0 ? (
          <div className="p-4 rounded-lg bg-brand-bg/40 border border-brand-border/60 text-center text-xs text-brand-text-dim">
            No classes scheduled for today.
          </div>
        ) : (
          <div className="grid gap-2 sm:grid-cols-2">
            {data.slots.map((slot) => {
              const isCancelled = slot.status === "CANCELLED";
              const isOverride = slot.status === "OVERRIDE";
              return (
                <div
                  key={slot.period}
                  className={`p-3.5 rounded-lg border transition-all ${
                    isCancelled
                      ? "bg-red-500/5 border-red-500/30 opacity-75"
                      : isOverride
                        ? "bg-amber-500/10 border-amber-500/40"
                        : "bg-brand-bg/50 border-brand-border/70"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2 mb-1.5">
                    <span className="text-[0.7rem] font-bold px-1.5 py-0.5 rounded bg-brand-border text-brand-text">
                      P{slot.period}
                    </span>
                    {isCancelled ? (
                      <span className="inline-flex items-center gap-1 text-[0.68rem] font-medium text-red-400 bg-red-500/10 px-1.5 py-0.5 rounded">
                        <XCircle size={11} /> Cancelled
                      </span>
                    ) : isOverride ? (
                      <span className="inline-flex items-center gap-1 text-[0.68rem] font-medium text-amber-400 bg-amber-500/10 px-1.5 py-0.5 rounded">
                        <AlertTriangle size={11} /> Override
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-[0.68rem] font-medium text-emerald-400 bg-emerald-500/10 px-1.5 py-0.5 rounded">
                        <CheckCircle2 size={11} /> Normal
                      </span>
                    )}
                  </div>
                  <div className="text-sm font-semibold text-brand-text truncate">
                    {slot.course}
                  </div>
                  <div className="text-xs text-brand-text-dim flex items-center gap-1 mt-1">
                    <MapPin size={12} className="shrink-0 text-brand-accent" />
                    <span className={isCancelled ? "line-through" : "font-mono font-medium text-brand-text"}>
                      {slot.room}
                    </span>
                    {slot.faculty && <span className="truncate">• {slot.faculty}</span>}
                  </div>
                  {slot.override && (
                    <div className="text-[0.68rem] text-amber-300/90 mt-1 italic">
                      {slot.override}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Update Timetable Form */}
      <div className="pt-4 border-t border-brand-border">
        <h2 className="text-xs font-semibold text-brand-text-dim uppercase tracking-wider mb-3">
          Submit Room Override or Cancellation
        </h2>
        <form onSubmit={handleSubmit} className="space-y-3 bg-brand-bg/40 p-4 rounded-xl border border-brand-border/60">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label htmlFor="tt-period" className="block text-[0.72rem] text-brand-text-dim mb-1">
                Period
              </label>
              <select
                id="tt-period"
                value={period}
                onChange={(e) => setPeriod(Number(e.target.value))}
                className="w-full bg-brand-card border border-brand-border rounded-lg px-2.5 py-1.5 text-xs text-brand-text outline-none focus:border-brand-accent"
              >
                {TIMETABLE_PERIODS.map((p) => (
                  <option key={p} value={p}>
                    Period {p}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="tt-course" className="block text-[0.72rem] text-brand-text-dim mb-1">
                Course Code
              </label>
              <input
                id="tt-course"
                type="text"
                value={courseCode}
                onChange={(e) => setCourseCode(e.target.value.toUpperCase())}
                placeholder="e.g. DLAC, GENAI, CIS"
                required
                className="w-full bg-brand-card border border-brand-border rounded-lg px-2.5 py-1.5 text-xs text-brand-text outline-none focus:border-brand-accent uppercase"
              />
            </div>
            <div>
              <label htmlFor="tt-action" className="block text-[0.72rem] text-brand-text-dim mb-1">
                Action
              </label>
              <select
                id="tt-action"
                value={status}
                onChange={(e) => setStatus(e.target.value as "OVERRIDE" | "CANCELLED")}
                className="w-full bg-brand-card border border-brand-border rounded-lg px-2.5 py-1.5 text-xs text-brand-text outline-none focus:border-brand-accent"
              >
                <option value="OVERRIDE">Room Override</option>
                <option value="CANCELLED">Cancel Class</option>
              </select>
            </div>
          </div>

          {status === "OVERRIDE" && (
            <div>
              <label htmlFor="tt-room" className="block text-[0.72rem] text-brand-text-dim mb-1">
                New Room Number
              </label>
              <input
                id="tt-room"
                type="text"
                value={room}
                onChange={(e) => setRoom(e.target.value.toUpperCase())}
                placeholder="e.g. HC-15C, H-005, H107A"
                required
                className="w-full bg-brand-card border border-brand-border rounded-lg px-2.5 py-1.5 text-xs text-brand-text outline-none focus:border-brand-accent uppercase"
              />
            </div>
          )}

          <div className="flex justify-end pt-2">
            <button
              type="submit"
              disabled={submitting}
              className="px-4 py-2 rounded-lg bg-brand-accent hover:bg-brand-accent/90 text-brand-bg text-xs font-semibold transition-colors disabled:opacity-50 flex items-center gap-1.5 spring-click"
            >
              {submitting ? "Applying..." : "Update Timetable"}
            </button>
          </div>
        </form>
      </div>
    </ModalDialog>
  );
}

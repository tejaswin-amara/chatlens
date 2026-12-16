"use client";

import { useEffect, useState } from "react";
import { Bot, RefreshCw, CheckCircle2, Clock, History, AlertCircle } from "lucide-react";
import clsx from "clsx";
import type { SparkStatus } from "@/types";
import ModalDialog from "@/components/ModalDialog";

interface SparkStatusModalProps {
  open: boolean;
  onClose: () => void;
  onRefresh: () => Promise<SparkStatus>;
}

export default function SparkStatusModal({ open, onClose, onRefresh }: SparkStatusModalProps) {
  const [status, setStatus] = useState<SparkStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    onRefresh()
      .then((res) => {
        if (!cancelled) {
          setStatus(res);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Could not retrieve daemon status.");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, onRefresh]);

  const handleManualRefresh = () => {
    setRefreshing(true);
    onRefresh()
      .then((res) => {
        setStatus(res);
        setError(null);
      })
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : "Could not retrieve daemon status.");
      })
      .finally(() => setRefreshing(false));
  };

  const loading = refreshing || (open && !status && !error);
  const pending = status?.pending ?? [];
  const writes = status?.writes ?? [];
  const seenMessages = status?.seen_messages ?? 0;
  const mode = status?.mode ?? "unknown";
  const statusText = status?.status ?? (error ? "error" : "unknown");
  const errorDetail = error || (status?.status === "error" ? status.error : undefined);

  return (
    <ModalDialog
      open={open}
      onClose={onClose}
      title="SPARK Personal Assistant Daemon"
      subtitle="Headless Telegram & Google Workspace Bridge (IST)"
      icon={
        <div className="w-8 h-8 rounded-full bg-brand-accent/10 border border-brand-accent/20 flex items-center justify-center text-brand-accent shrink-0">
          <Bot size={18} />
        </div>
      }
      headerActions={
        <button
          type="button"
          onClick={handleManualRefresh}
          disabled={loading}
          className="p-1.5 rounded-brand-sm border border-brand-border hover:bg-white/5 text-brand-text-dim hover:text-brand-text transition-colors disabled:opacity-50"
          title="Refresh status"
          aria-label="Refresh status"
        >
          <RefreshCw size={14} className={clsx(loading && "motion-safe:animate-spin")} />
        </button>
      }
      maxWidthClass="max-w-2xl"
      bodyClassName="p-6 space-y-6 text-[0.8rem]"
    >
      {loading && !status && !error ? (
        <div className="flex flex-col items-center justify-center py-12 gap-3">
          <div className="w-6 h-6 border-2 border-brand-accent border-t-transparent rounded-full motion-safe:animate-spin" />
          <span className="text-brand-text-dim text-xs">Querying SPARK SQLite State...</span>
        </div>
      ) : errorDetail && !status ? (
        <div role="alert" className="p-4 rounded-brand-sm border border-red-500/30 bg-red-500/10 text-red-300 flex items-center gap-2">
          <AlertCircle size={16} className="shrink-0" />
          <span>{errorDetail}</span>
        </div>
      ) : !status ? (
        <div className="text-center py-10 text-brand-text-dim">
          Could not retrieve daemon status.
        </div>
      ) : (
        <>
          {errorDetail && (
            <div role="alert" className="p-3 rounded-brand-sm border border-red-500/30 bg-red-500/10 text-red-300 flex items-center gap-2">
              <AlertCircle size={16} className="shrink-0" />
              <span>{errorDetail}</span>
            </div>
          )}

          {/* Status Overview Grid */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div className="bg-brand-card border border-brand-border rounded-brand-sm p-3.5">
              <div className="text-[0.7rem] text-brand-text-dim mb-1">Daemon Status</div>
              <div className="flex items-center gap-1.5 font-semibold">
                <span
                  className={clsx(
                    "w-2 h-2 rounded-full",
                    statusText === "online"
                      ? "bg-emerald-400"
                      : statusText === "error"
                        ? "bg-red-400"
                        : "bg-amber-400"
                  )}
                />
                <span
                  className={
                    statusText === "online"
                      ? "text-emerald-400"
                      : statusText === "error"
                        ? "text-red-400"
                        : "text-amber-400"
                  }
                >
                  {statusText.toUpperCase()}
                </span>
              </div>
            </div>

            <div className="bg-brand-card border border-brand-border rounded-brand-sm p-3.5">
              <div className="text-[0.7rem] text-brand-text-dim mb-1">Execution Mode</div>
              <div className="font-semibold text-brand-accent uppercase tracking-wide">
                {mode}
              </div>
            </div>

            <div className="bg-brand-card border border-brand-border rounded-brand-sm p-3.5">
              <div className="text-[0.7rem] text-brand-text-dim mb-1">Ingested Messages</div>
              <div className="font-semibold text-brand-text-bright">
                {seenMessages.toLocaleString()}
              </div>
            </div>
          </div>

          {status.message && (
            <div className="p-3 bg-brand-card/40 border border-brand-border rounded-brand-sm text-brand-text-dim flex items-center gap-2">
              <AlertCircle size={16} className="text-brand-accent shrink-0" />
              <span>{status.message}</span>
            </div>
          )}

          {/* Pending Approvals */}
          <div>
            <div className="flex items-center gap-2 mb-2 font-medium text-brand-text-bright">
              <Clock size={14} className="text-amber-400" />
              <span>Pending Confirmations (Bot Owner Review)</span>
              <span className="text-xs px-1.5 py-0.2 rounded bg-amber-400/10 text-amber-400 border border-amber-400/20">
                {pending.length}
              </span>
            </div>

            {pending.length === 0 ? (
              <div className="p-3.5 border border-brand-border/60 rounded-brand-sm bg-brand-card/20 text-brand-text-dim text-xs">
                No pending actions waiting for owner approval.
              </div>
            ) : (
              <div className="border border-brand-border rounded-brand-sm overflow-hidden divide-y divide-brand-border">
                {pending.map((p) => (
                  <div key={p.id} className="p-2.5 px-3 bg-brand-card/30 flex items-center justify-between text-xs">
                    <span className="font-mono text-brand-accent">#{p.id}</span>
                    <span className="text-brand-text truncate max-w-[280px]">{p.event}</span>
                    <span className="px-2 py-0.5 rounded text-[0.65rem] bg-amber-500/10 text-amber-400 border border-amber-500/20 font-medium">
                      {p.status}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Recent Writes & Undo Log */}
          <div>
            <div className="flex items-center gap-2 mb-2 font-medium text-brand-text-bright">
              <History size={14} className="text-brand-accent" />
              <span>Recent State Writes &amp; Undo Ledger</span>
            </div>

            {writes.length === 0 ? (
              <div className="p-3.5 border border-brand-border/60 rounded-brand-sm bg-brand-card/20 text-brand-text-dim text-xs">
                No writes recorded in the current session.
              </div>
            ) : (
              <div className="border border-brand-border rounded-brand-sm overflow-hidden divide-y divide-brand-border">
                {writes.map((w) => (
                  <div key={w.id} className="p-2.5 px-3 bg-brand-card/30 flex items-center justify-between text-xs">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-brand-text-dim">#{w.id}</span>
                      <span className="font-semibold text-brand-text-bright">{w.kind}</span>
                      <span className="text-brand-text-dim font-mono text-[0.7rem] truncate max-w-[200px]">
                        {w.event_id}
                      </span>
                    </div>
                    {w.undone ? (
                      <span className="text-rose-400 text-[0.7rem] bg-rose-500/10 px-2 py-0.5 rounded border border-rose-500/20">
                        Undone
                      </span>
                    ) : (
                      <span className="text-emerald-400 text-[0.7rem] bg-emerald-500/10 px-2 py-0.5 rounded border border-emerald-500/20 flex items-center gap-1">
                        <CheckCircle2 size={12} /> Applied
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </ModalDialog>
  );
}

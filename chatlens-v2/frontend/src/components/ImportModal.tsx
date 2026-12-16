'use client';

import { useState, useEffect, useRef, useCallback } from 'react';
import { Upload } from 'lucide-react';
import clsx from 'clsx';
import ModalDialog from '@/components/ModalDialog';

interface ImportModalProps {
  open: boolean;
  onClose: () => void;
  onImportComplete: () => void;
  onToast: (message: string, type: 'success' | 'error' | 'info') => void;
  api: {
    uploadFile: (file: File, platform: 'whatsapp' | 'telegram') => Promise<{ status: string; task_id?: string; count?: number; error?: string }>;
    getTaskStatus: (taskId: string) => Promise<{ status: string; count?: number; error?: string }>;
    checkTelegramStatus: () => Promise<{ authorized: boolean }>;
    sendTelegramCode: (phone: string) => Promise<{ success: boolean; phone_code_hash: string }>;
    verifyTelegramCode: (phone: string, code: string, hash: string) => Promise<{ success: boolean; count?: number }>;
    syncTelegramLive: () => Promise<{ success: boolean; count?: number }>;
  };
}

export default function ImportModal({ open, onClose, onImportComplete, onToast, api }: ImportModalProps) {
  const [modalTab, setModalTab] = useState<'file' | 'live'>('file');
  const [importStatus, setImportStatus] = useState('');
  const [tgPhone, setTgPhone] = useState('');
  const [tgCode, setTgCode] = useState('');
  const [tgHash, setTgHash] = useState('');
  const [tgStep, setTgStep] = useState<'phone' | 'code'>('phone');
  const [tgLoading, setTgLoading] = useState(false);
  const [tgAuthorized, setTgAuthorized] = useState(false);
  const [dragOver, setDragOver] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const pollIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const closeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearTimers = useCallback(() => {
    if (pollIntervalRef.current) {
      clearInterval(pollIntervalRef.current);
      pollIntervalRef.current = null;
    }
    if (closeTimerRef.current) {
      clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (!open) {
      clearTimers();
    }
    return clearTimers;
  }, [open, clearTimers]);

  // Check Telegram auth when live tab opens
  useEffect(() => {
    if (!open || modalTab !== 'live') return;
    let cancelled = false;
    api.checkTelegramStatus().then((res) => {
      if (!cancelled) setTgAuthorized(res.authorized);
    }).catch(() => {});
    return () => { cancelled = true; };
  }, [open, modalTab, api]);

  const handleFileUpload = useCallback(async (file: File) => {
    const ext = file.name.split('.').pop()?.toLowerCase();
    let platform: 'whatsapp' | 'telegram';
    if (ext === 'txt' || ext === 'zip') {
      platform = 'whatsapp';
    } else if (ext === 'json') {
      platform = 'telegram';
    } else {
      onToast('Unsupported file type. Use .txt (WhatsApp), .json (Telegram), or .zip.', 'error');
      return;
    }

    clearTimers();
    setImportStatus('Uploading…');
    try {
      const res = await api.uploadFile(file, platform);
      if (res.status === 'ok' || res.status === 'success' || res.status === 'done') {
        setImportStatus(`Imported ${res.count ?? 0} messages`);
        onToast(`Imported ${res.count ?? 0} messages from ${platform}`, 'success');
        onImportComplete();
      } else if (res.status === 'processing' && res.task_id) {
        setImportStatus('Processing import in background...');
        onToast('Upload accepted. Processing in background...', 'info');
        const taskId = res.task_id;
        pollIntervalRef.current = setInterval(async () => {
          try {
            const task = await api.getTaskStatus(taskId);
            if (task.status === 'SUCCESS') {
              clearTimers();
              setImportStatus(`Imported ${task.count ?? 0} messages`);
              onToast(`Imported ${task.count ?? 0} messages from ${platform}`, 'success');
              onImportComplete();
            } else if (task.status === 'FAILURE') {
              clearTimers();
              setImportStatus(task.error || 'Import failed');
              onToast(task.error || 'Import failed', 'error');
            }
          } catch {
            clearTimers();
          }
        }, 1500);
      } else {
        setImportStatus(res.error || 'Import failed');
        onToast(res.error || 'Import failed', 'error');
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Upload error';
      setImportStatus(msg);
      onToast(msg, 'error');
    }
  }, [api, onToast, onImportComplete, clearTimers]);

  const handleDrop = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    const file = e.dataTransfer.files[0];
    if (file) void handleFileUpload(file);
  }, [handleFileUpload]);

  const handleSendCode = async () => {
    setTgLoading(true);
    try {
      const res = await api.sendTelegramCode(tgPhone);
      if (res.success && res.phone_code_hash === 'ALREADY_AUTHORIZED') {
        setTgAuthorized(true);
        setImportStatus('Already connected — you can sync now');
      } else if (res.success) {
        setTgHash(res.phone_code_hash);
        setTgStep('code');
        setImportStatus('Code sent — check your Telegram app');
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Failed to send code';
      onToast(msg, 'error');
    } finally {
      setTgLoading(false);
    }
  };

  const handleVerify = async () => {
    setTgLoading(true);
    try {
      const res = await api.verifyTelegramCode(tgPhone, tgCode, tgHash);
      if (res.success) {
        onToast(`Synced ${res.count ?? 0} messages from Telegram`, 'success');
        onImportComplete();
        clearTimers();
        closeTimerRef.current = setTimeout(onClose, 1500);
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Verification failed';
      onToast(msg, 'error');
    } finally {
      setTgLoading(false);
    }
  };

  const handleSyncLive = async () => {
    setTgLoading(true);
    try {
      const res = await api.syncTelegramLive();
      if (res.success) {
        onToast(`Synced ${res.count ?? 0} live messages`, 'success');
        onImportComplete();
        clearTimers();
        closeTimerRef.current = setTimeout(onClose, 1500);
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Sync failed';
      onToast(msg, 'error');
    } finally {
      setTgLoading(false);
    }
  };

  const inputClass = 'w-full px-3 py-2 rounded-brand-sm border border-brand-border bg-brand-card text-sm focus:border-brand-accent outline-none';
  const btnClass = 'w-full py-2 rounded-brand-sm bg-brand-accent/10 border border-brand-accent/30 text-brand-accent text-sm font-medium hover:bg-brand-accent/20 disabled:opacity-50 spring-click';

  return (
    <ModalDialog
      open={open}
      onClose={onClose}
      title="Import Data"
      maxWidthClass="max-w-[400px]"
      headerClassName="bg-transparent pb-4 border-b-0"
      bodyClassName="px-6 pb-6 pt-0"
    >
      {/* Tab Bar */}
      <div role="tablist" aria-label="Import method" className="flex gap-2 mb-4 border-b border-brand-border/60 pb-2">
        {(['file', 'live'] as const).map((tab) => {
          const selected = modalTab === tab;
          return (
            <button
              key={tab}
              type="button"
              role="tab"
              aria-selected={selected}
              onClick={() => setModalTab(tab)}
              className={clsx(
                'relative px-3 py-1.5 rounded text-sm font-medium transition-colors',
                selected
                  ? 'bg-brand-accent/15 text-brand-accent border-b-2 border-brand-accent'
                  : 'text-brand-text-dim hover:text-brand-text'
              )}
            >
              {tab === 'file' ? 'File Upload' : 'Telegram Live'}
            </button>
          );
        })}
      </div>

      {/* File Upload Tab */}
      {modalTab === 'file' && (
        <div role="tabpanel" aria-label="File Upload">
          <p className="text-sm text-brand-text-dim mb-3">
            Upload a WhatsApp export (.txt), Telegram export (.json), or archive (.zip).
          </p>

          <button
            type="button"
            onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
            onDragLeave={() => setDragOver(false)}
            onDrop={handleDrop}
            onClick={() => fileInputRef.current?.click()}
            className={clsx(
              'w-full border-2 border-dashed rounded-brand-sm p-8 flex flex-col items-center justify-center gap-2 cursor-pointer transition-colors',
              dragOver ? 'border-brand-accent bg-brand-accent/5' : 'border-brand-border hover:border-brand-accent/50'
            )}
          >
            <Upload size={24} className="text-brand-text-dim" />
            <span className="text-sm text-brand-text-dim">Click or drag file here</span>
          </button>

          <input
            ref={fileInputRef}
            type="file"
            accept=".txt,.json,.zip"
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) void handleFileUpload(file);
              e.target.value = '';
            }}
          />
        </div>
      )}

      {/* Telegram Live Tab */}
      {modalTab === 'live' && (
        <div role="tabpanel" aria-label="Telegram Live">
          {tgAuthorized ? (
            <div>
              <p className="text-sm text-brand-text-dim mb-3">You are already connected.</p>
              <button type="button" className={btnClass} disabled={tgLoading} onClick={() => void handleSyncLive()}>
                {tgLoading ? 'Syncing…' : 'Sync Live Messages'}
              </button>
            </div>
          ) : tgStep === 'phone' ? (
            <div className="flex flex-col gap-3">
              <input
                type="tel"
                placeholder="Phone number (e.g. +1234567890)"
                aria-label="Telegram phone number"
                value={tgPhone}
                onChange={(e) => setTgPhone(e.target.value)}
                disabled={tgLoading}
                className={inputClass}
              />
              <button type="button" className={btnClass} disabled={tgLoading || !tgPhone.trim()} onClick={() => void handleSendCode()}>
                {tgLoading ? 'Sending…' : 'Send Code'}
              </button>
            </div>
          ) : (
            <div className="flex flex-col gap-3">
              <input
                type="text"
                placeholder="Enter verification code"
                aria-label="Verification code"
                value={tgCode}
                onChange={(e) => setTgCode(e.target.value)}
                disabled={tgLoading}
                className={inputClass}
              />
              <button type="button" className={btnClass} disabled={tgLoading || !tgCode.trim()} onClick={() => void handleVerify()}>
                {tgLoading ? 'Verifying…' : 'Verify & Sync'}
              </button>
            </div>
          )}
        </div>
      )}

      {/* Status Line */}
      {importStatus && (
        <p className="text-center text-sm text-brand-accent mt-4">{importStatus}</p>
      )}
    </ModalDialog>
  );
}

"use client";

import { useState } from "react";
import { BookOpen, Search, CheckCircle, Cpu, HelpCircle, Calendar } from "lucide-react";
import ModalDialog from "@/components/ModalDialog";

interface ExamPrepModalProps {
  isOpen: boolean;
  onClose: () => void;
}

const T05_MILESTONES = [
  {
    event: "Mid-Term Examinations (with Classwork)",
    date: "14 Dec – 19 Dec 2026",
    term: "T05",
    notes: "Covers core units for DLAC, GENAI, CIS, and CNNP.",
  },
  {
    event: "Lab Examinations (with Classwork)",
    date: "18 Jan – 23 Jan 2027",
    term: "T05",
    notes: "Skill & practical assessments across assigned sections.",
  },
  {
    event: "Sem-End Lab Examinations",
    date: "25 Jan – 30 Jan 2027",
    term: "T05",
    notes: "Final practical evaluation; last instruction day 28 Jan 2027.",
  },
  {
    event: "Sem-End Theory Exams & Hackathon",
    date: "01 Feb – 07 Feb 2027",
    term: "T05",
    notes: "End-of-trimester theory exams and capstone demos.",
  },
];

const T05_STUDY_TOPICS = [
  {
    id: 1,
    course: "DLAC (25CS3112E)",
    title: "Deep Learning With Accelerated Computing",
    summary: "GPU tensor pipelines, mixed precision, convolutional & transformer architectures, and batch normalization.",
    viva: [
      "Why does mixed-precision (FP16/BF16) training use loss scaling?",
      "How do CUDA streams and pinned memory reduce host-to-device bottlenecks?",
    ],
  },
  {
    id: 2,
    course: "GENAI (25CS2207E)",
    title: "Generative AI & AI Platform Engineering",
    summary: "Transformer attention, retrieval-augmented generation (RAG), vector embeddings, and structured tool calling.",
    viva: [
      "How do chunk size and embedding dimensionality affect RAG recall vs latency?",
      "Why must untrusted retrieved context be isolated from system instructions?",
    ],
  },
  {
    id: 3,
    course: "CIS (25CS2206E)",
    title: "Cloud Infrastructure & Services",
    summary: "Container orchestration, reverse proxies, least-privilege IAM, health probes, and stateless scaling.",
    viva: [
      "What is the difference between liveness and readiness probes in container deployments?",
      "Why should static asset caches still emit security headers?",
    ],
  },
  {
    id: 4,
    course: "CNNP (25CS2208E)",
    title: "Computer Networks & Network Programming",
    summary: "TCP congestion control, TLS handshakes, non-blocking sockets, HTTP/2 multiplexing, and DNS resolution.",
    viva: [
      "How does TCP slow start interact with congestion avoidance after packet loss?",
      "Why do persistent connections and keep-alive reduce tail latency?",
    ],
  },
];

export default function ExamPrepModal({ isOpen, onClose }: ExamPrepModalProps) {
  const [filter, setFilter] = useState("");

  const query = filter.trim().toLowerCase();
  const filteredTopics = query
    ? T05_STUDY_TOPICS.filter(
        (topic) =>
          topic.course.toLowerCase().includes(query) ||
          topic.title.toLowerCase().includes(query) ||
          topic.summary.toLowerCase().includes(query) ||
          topic.viva.some((v) => v.toLowerCase().includes(query))
      )
    : T05_STUDY_TOPICS;

  return (
    <ModalDialog
      open={isOpen}
      onClose={onClose}
      title="Term T05 · Exam & Viva Reference"
      subtitle="Static T05 calendar milestones and course study checklist (Nov 2026 – Feb 2027)"
      icon={<BookOpen className="text-purple-400 shrink-0" size={22} />}
      maxWidthClass="max-w-4xl"
      headerClassName="p-5 bg-gradient-to-r from-purple-500/10 via-brand-accent/10 to-transparent"
      bodyClassName="p-5 space-y-6"
      footer={
        <div className="p-3 px-5 border-t border-brand-border bg-brand-card/30 flex items-center justify-between text-xs text-brand-text-dim">
          <span>Static T05 reference guide · Open Deadlines for live calendar &amp; tasks</span>
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-1.5 rounded-brand-sm bg-purple-500/20 text-purple-300 hover:bg-purple-500/30 transition-colors font-medium text-xs"
          >
            Close
          </button>
        </div>
      }
    >
      {/* Exam Milestone Cards */}
      <div>
        <h2 className="text-xs font-semibold uppercase tracking-wider text-purple-400 mb-3 flex items-center gap-1.5">
          <Calendar size={14} /> Official T05 Exam Windows
        </h2>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {T05_MILESTONES.map((exam) => (
            <div
              key={exam.event}
              className="p-4 rounded-brand-sm border border-purple-500/20 bg-purple-500/5 flex flex-col justify-between"
            >
              <div>
                <span className="text-[0.65rem] font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-purple-500/20 text-purple-300">
                  {exam.term}
                </span>
                <h3 className="text-sm font-semibold text-brand-text-bright mt-2">
                  {exam.event}
                </h3>
                <p className="text-xs text-brand-text-dim mt-0.5">{exam.notes}</p>
              </div>
              <div className="mt-3 pt-2.5 border-t border-purple-500/15 flex items-center gap-2 text-xs text-brand-text">
                <Calendar size={13} className="text-purple-400 shrink-0" />
                <span>{exam.date}</span>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Search bar */}
      <div className="relative">
        <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-brand-text-dim" />
        <input
          type="text"
          aria-label="Filter exam preparation topics"
          placeholder="Filter T05 courses, topics, or viva questions (e.g. DLAC, RAG, TCP)..."
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          className="w-full pl-9 pr-3 py-2 rounded-brand-sm border border-brand-border bg-brand-card text-xs text-brand-text outline-none focus:border-purple-400 transition-colors placeholder-brand-text-dim"
        />
      </div>

      {/* Course Study Topics */}
      <div className="space-y-4">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-brand-accent flex items-center gap-1.5">
          <Cpu size={14} /> T05 Course Review &amp; Viva Prompts
        </h2>
        {filteredTopics.map((topic) => (
          <div
            key={topic.id}
            className="p-4 rounded-brand-sm border border-brand-border bg-brand-card/50 hover:bg-brand-card transition-colors space-y-2.5"
          >
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-2">
                <span className="px-2 py-0.5 rounded-full bg-brand-accent/15 text-brand-accent text-[0.65rem] font-bold shrink-0">
                  {topic.course}
                </span>
                <h3 className="text-sm font-medium text-brand-text-bright">{topic.title}</h3>
              </div>
              <CheckCircle size={14} className="text-emerald-400 shrink-0 mt-0.5" />
            </div>
            <p className="text-xs text-brand-text-dim">{topic.summary}</p>
            <div className="pt-2 border-t border-brand-border/40 space-y-1.5">
              <span className="text-[0.65rem] font-bold uppercase tracking-wider text-purple-400 flex items-center gap-1">
                <HelpCircle size={11} /> Sample Viva Questions:
              </span>
              {topic.viva.map((v, i) => (
                <p key={i} className="text-xs text-brand-text leading-relaxed">
                  • {v}
                </p>
              ))}
            </div>
          </div>
        ))}
      </div>
    </ModalDialog>
  );
}

import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "ChatLens — AI-Powered Chat Analysis",
  description:
    "Analyze your Telegram and WhatsApp conversations with AI. Summaries, sentiment analysis, relationship mapping, and interactive Q&A — all local-first.",
  keywords: ["chat analysis", "telegram", "whatsapp", "AI", "sentiment analysis", "conversation insights"],
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="min-h-dvh antialiased">
      <body className="min-h-dvh flex flex-col">{children}</body>
    </html>
  );
}

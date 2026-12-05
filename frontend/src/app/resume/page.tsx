import type { Metadata } from "next";

import { ResumeFlow } from "@/components/resume/resume-flow";
import { SiteHeader } from "@/components/site-header";

export const metadata: Metadata = { title: "Read your resume · JobMatch" };

export default function ResumePage() {
  return (
    <div className="min-h-dvh">
      <SiteHeader current="profile" skipLabel="Skip to your resume" />
      <main id="main" className="mx-auto w-full max-w-3xl px-4 pt-10 pb-20 sm:px-6 sm:pt-14">
        <h1 className="font-serif text-4xl leading-tight font-medium tracking-tight sm:text-5xl">Read your resume</h1>
        <p className="mt-3 mb-8 max-w-prose text-muted">
          We pick out your experience, skills and education, and you check each one before anything is saved.
        </p>
        <ResumeFlow />
      </main>
    </div>
  );
}

import type { Messages } from "@/lib/i18n/types";

/** English UI text, "landing" part. Typed from the Korean file: a missing or extra key is a TypeScript error. */
export const landing: Messages<"landing"> = {
  landing: {
    hero: {
      eyebrow: "An AI workspace for work in Korean",
      title: "Documents, meetings, contracts: AI answers with sources",
      subtitle:
        "Get cited answers from your company documents and turn meeting recordings into minutes and action items. Check a resume or a lease contract right now, no login needed.",
      noLogin: "No login",
      career: { title: "Analyze my resume →", body: "Compare it with a job posting: strengths, gaps and likely interview questions." },
      lease: { title: "Check my contract →", body: "Warning signs in a jeonse or wolse contract, and the deposit ratio from real sale prices." },
    },
    products: {
      title: "One AI core, five tools",
      subtitle: "Built on one backend that shares retrieval, document processing, agents and monitoring.",
      public: "No login",
      team: "Team workspace",
      documents: { name: "Document assistant", body: "Search PDF, DOCX and HWP files and see the source passage behind every answer." },
      meetings: { name: "Meeting assistant", body: "Turn a meeting recording into Korean minutes and action items per owner." },
      lease: { name: "Lease checker", body: "Reads the contract and shows risky clauses, documents to check and the deposit ratio." },
      career: { name: "Career assistant", body: "Compares a resume with a job posting, reviews the portfolio and writes interview questions." },
      hiring: { name: "Hiring", body: "Compares applicants on job criteria only. Unrelated conditions are removed and people decide." },
      preview: {
        label: "Example screen: {name}",
        documents: {
          question: "How many days of annual leave do I get?",
          answer: "After one year of work you get 15 days of paid leave",
          answer2: "From the third year, one day is added every two years",
          source: "Work rules.pdf · Art. 13 Annual leave",
          input: "Ask your team documents",
        },
        meetings: {
          title: "Weekly meeting · Dec 10",
          decision: "Decision: ship the new onboarding guide this week",
          task1: "Final review of the onboarding guide",
          task2: "Summarize customer feedback",
          owner1: "K",
          owner2: "L",
          due1: "Friday",
          due2: "Next week",
        },
        lease: {
          ratio: "Deposit ratio",
          caution: "Caution",
          scaleLow: "Safe",
          scaleHigh: "Risky",
          note: "Based on 3 recent sale prices",
        },
        career: {
          score: "Match",
          points: "pts",
          matched: "Matched",
          missing: "To improve",
        },
        hiring: {
          applicant: "Applicant {n}",
          score: "Score",
          stage: "Stage",
          screen: "Passed screening",
          review: "In review",
          blind: "Name, age, gender hidden",
        },
      },
    },
    how: {
      title: "How it works",
      steps: {
        upload: { title: "Upload", body: "A document, a meeting recording, a resume or a photo of a contract." },
        analyze: { title: "Analyze", body: "Korean-aware search and AI read it and find the evidence." },
        verify: { title: "Verify", body: "Every answer shows its sources, so you can check it yourself." },
      },
    },
    trust: {
      title: "Only the personal data we need",
      anonymous: {
        title: "Anonymous files are not stored",
        body: "Resumes and contracts uploaded without login are processed in server memory only and never saved. You can redact personal data before uploading.",
      },
      pipa: {
        title: "Built for Korea's PIPA",
        body: "What we collect and how long we keep it is listed in the privacy policy. Deleting your account deletes your personal data.",
      },
      blind: {
        title: "Blind hiring",
        body: "Conditions unrelated to the job, like age, gender or hometown, are removed from the criteria. AI helps compare; people decide.",
      },
    },
  },
};

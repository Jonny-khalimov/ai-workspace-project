"use client";

import Link from "next/link";

import { type Locale, useI18n } from "@/lib/i18n";

/**
 * Step 11: what we store, why, for how long, which AI providers see it, and how to delete it
 * (Korea's Personal Information Protection Act, PIPA). Public page: no login needed.
 * The text lives here (not in the i18n dictionaries) because it is one long document per language.
 */

type Section = { title: string; items: string[] };
type Policy = { title: string; intro: string; updated: string; sections: Section[]; back: string; login: string };

const POLICY: Record<Locale, Policy> = {
  ko: {
    title: "개인정보 처리방침",
    intro:
      "AI Workspace는 회사 문서에 대한 질문 답변, 검색, 업무 보조(이메일·일정 초안)를 제공합니다. 이 페이지는 어떤 정보를 왜, 얼마나 오래 보관하고 누가 처리하는지, 그리고 어떻게 삭제할 수 있는지 설명합니다.",
    updated: "최종 수정: 2026년 12월",
    sections: [
      {
        title: "1. 수집하는 정보와 목적",
        items: [
          "계정: 이메일, 이름, 회사 이름, 역할(관리자/멤버). 로그인과 회사·팀 단위 접근 권한 관리에 사용합니다.",
          "문서: 업로드한 파일 원본, 추출한 텍스트, 검색용 조각(청크)과 벡터. 질문 답변과 검색에 사용하며, 같은 팀 멤버만 볼 수 있습니다.",
          "회의: 녹음 파일, 대화 기록(발언 내용과 화자), 회의록, 할 일, 참석자 이름, 그리고 참석자 전원의 동의를 누가 언제 확인했는지. 회의록 작성과 검색에 사용하며, 같은 팀 멤버(나만 보기 회의는 만든 사람)만 볼 수 있습니다.",
          "대화: 질문, AI 답변, 인용 출처, 답변에 대한 피드백(좋아요/싫어요). 대화 기록 표시와 품질 개선에 사용합니다.",
          "AI 작업 기록: 작업 단계, 승인 요청(이메일·일정 초안), 승인/거절 결과, 생성한 보고서. 사람이 승인한 작업만 실행하기 위해 보관합니다.",
          "보안 기록: 요청 한도 초과, 차단된 받는 사람, 의심 문서 등 보안 이벤트. 이메일·전화번호 등은 가려서(마스킹) 저장하며 관리자만 볼 수 있습니다.",
          "활동 기록: 멤버의 가입·로그인·로그아웃·계정 삭제, 실패한 가입·로그인 시도와 그 이유, 가입 키 발송 결과, 브라우저와 기기 종류. 소속 회사의 관리자에게만 보이며 계정 보안 확인에 사용합니다. 멤버가 아닌 사람의 이메일은 가려서 저장하고, IP 주소와 위치는 저장하지 않습니다.",
          "계약서 위험 분석(로그인 없는 공개 페이지): 계약서 사진과 등기부등본은 메모리에서만 처리하고 저장하지 않습니다. 이용 건수(날짜, 종류, 처리 시간)만 남으며 내용·주소·이용자는 기록하지 않습니다. 로그인한 사용자가 '내 문서에 저장'을 누른 경우에만 '나만 보기' 문서로 저장합니다.",
          "이력서 분석(로그인 없는 공개 페이지 /career): 이력서, 자기소개서, 채용공고, 포트폴리오는 메모리에서만 처리하고 저장하지 않습니다. 이용 건수(날짜, 종류, 처리 시간)만 남습니다. 로그인한 사용자가 '내 문서에 저장'을 누른 경우에만 '나만 보기' 문서로 저장합니다.",
          "채용 도구(회사 워크스페이스): 올린 이력서 원본 파일은 저장하지 않습니다. 이름·연락처와 나이, 성별, 혼인 여부, 가족, 출신지역, 출신학교 등을 지운 본문, 점수, AI 요약, 면접 질문을 저장합니다. 이름·연락처·링크는 따로 보관하며 채용 권한이 있는 사람이 열람하면 기록이 남습니다. 관리자와 채용 권한이 있는 멤버만 볼 수 있습니다.",
          "요청 횟수 기록: 남용 방지를 위한 짧은 기간의 카운터. 로그인 전 요청은 IP 주소가 아니라 IP의 해시값만 저장합니다.",
        ],
      },
      {
        title: "2. 보관 기간",
        items: [
          "계정·문서·대화: 사용자가 삭제하거나 계정·회사를 삭제할 때까지 보관합니다.",
          "관리자는 오래된 대화를 자동 삭제하는 보관 기간을 설정할 수 있습니다(기본값: 꺼짐).",
          "회의 녹음: 업로드 후 30일(기본값)이 지나면 들을 수 없게 되고 파일이 삭제됩니다. 대화 기록과 회의록은 회의를 삭제할 때까지 보관합니다.",
          "활동 기록: 90일 후 삭제합니다.",
          "지원자 정보: 채용 공고를 마감하고 180일(기본값)이 지나면 자동으로 삭제합니다. 그 전에도 담당자가 지원자나 공고를 직접 삭제할 수 있습니다.",
          "답변 캐시: 최대 7일. 승인 요청: 30분 후 만료. 요청 횟수 카운터: 짧은 시간 창이 지나면 정리됩니다.",
          "서버 로그에는 질문, 문서 내용, 이메일 본문을 기록하지 않습니다(크기와 ID만 기록).",
        ],
      },
      {
        title: "3. AI 서비스 제공자 (국외 처리)",
        items: [
          "호스팅: 데이터베이스·로그인·업로드 파일은 Supabase(서울 리전), API 서버는 Google Cloud Run(서울 리전), 웹 화면은 Vercel에서 제공합니다.",
          "이메일 발송: 가입 인증, 직원 가입 키, 승인한 업무 메일은 Gmail(Google, 미국)로 발송될 수 있습니다. 받는 사람 주소와 메일 내용이 전달됩니다.",
          "Google Gemini(미국): 답변 생성, 검색어 재작성, 검색 결과 순위, 문서 벡터(임베딩), 스캔 PDF 인식.",
          "Groq(미국): Gemini를 쓸 수 없을 때의 예비 답변 모델, 그리고 문서의 프롬프트 인젝션 검사(Llama Prompt Guard).",
          "회의 녹음: 음성은 글로 바꾸기 위해 Groq(Whisper)로, 화자를 구분하기 위해 Google Gemini로 전송됩니다. 회의록을 쓰기 위해 대화 기록 전체가 Gemini(또는 예비로 Groq)로 전송됩니다.",
          "계약서 위험 분석: 브라우저에서 개인정보를 가린 사진이 Google Gemini로 전송됩니다(원본은 기기를 떠나지 않습니다). 읽은 글의 일부는 인젝션 검사와 예비 설명을 위해 Groq로 전송될 수 있습니다. 시세 확인을 위해 주소는 행정안전부 도로명주소(juso.go.kr)로, 지역 코드와 조회 월은 공공데이터포털(data.go.kr)로 보냅니다. 자동 접속 방지는 Cloudflare Turnstile이 처리합니다.",
          "이력서 분석과 채용 도구: 이름, 연락처, 주소, 생년월일, 주민등록번호, 가족 사항을 지운 글이 Google Gemini(또는 예비로 Groq)로 전송됩니다. 채용 도구는 성별, 출신지역, 출신학교 등도 지웁니다. 채용공고 화면 캡처와 PDF 포트폴리오는 그림 그대로 Gemini로 전송됩니다. 포트폴리오 링크는 공개된 페이지만 우리 서버가 직접 읽습니다(GitHub 포함).",
          "질문과 관련된 문서 조각이 답변 생성을 위해 이 서비스들로 전송됩니다. 문서 전체가 한 번에 전송되지는 않습니다.",
          "중요: 이 데모는 각 서비스의 무료 요금제를 사용합니다. 무료 요금제에서는 제공자가 입력 내용을 서비스 개선에 사용하거나 사람이 검토할 수 있습니다. 샘플·데모 문서와 녹음만 올리고, 실제 회사 문서나 회의, 주민등록번호·건강 정보 등 개인정보가 담긴 자료는 올리지 마세요.",
          "모니터링(Langfuse)에는 모델 이름, 토큰 수, 지연 시간 등 메타데이터만 보내며 질문이나 문서 내용은 보내지 않습니다.",
        ],
      },
      {
        title: "4. 삭제와 이용자의 권리",
        items: [
          "대화는 채팅 화면에서 하나씩 삭제할 수 있고, 문서는 업로드한 팀에서 삭제할 수 있습니다(저장된 원본 파일도 삭제).",
          "회의는 만든 사람이나 관리자가 삭제할 수 있습니다. 녹음, 대화 기록, 회의록, 할 일이 모두 삭제됩니다. 참석자는 회의를 만든 사람이나 관리자에게 삭제를 요청할 수 있습니다.",
          "계정 삭제: 오른쪽 위 사용자 메뉴 → '계정 삭제'. 내 대화, 피드백, AI 작업 기록, 프로필과 로그인 정보가 삭제됩니다. 팀 문서는 팀에 남고 업로더는 '삭제된 사용자'로 표시됩니다.",
          "회사 삭제(관리자): 팀 관리 → 위험 구역 → '회사 워크스페이스 삭제'. 모든 멤버, 문서, 저장 파일, 대화가 삭제됩니다.",
          "열람·정정·삭제·처리정지 요청은 회사 워크스페이스의 관리자에게 하거나, 위 기능으로 직접 할 수 있습니다.",
        ],
      },
      {
        title: "5. 보호 조치",
        items: [
          "모든 데이터는 회사·팀 단위 행 수준 보안(RLS)으로 분리되어 다른 회사나 다른 팀이 볼 수 없습니다.",
          "AI가 이메일을 보내거나 일정을 만들기 전에는 항상 사용자의 승인이 필요하며, 같은 회사 구성원에게만 보낼 수 있습니다.",
          "녹음은 참석자 전원의 동의를 확인해야만 올리거나 시작할 수 있고, 마이크는 새 회의 페이지에서만 사용할 수 있습니다.",
          "업로드한 문서는 AI에게 지시를 내리려는 문장(프롬프트 인젝션)이 있는지 검사하고, 의심 문서는 표시합니다.",
        ],
      },
    ],
    back: "돌아가기",
    login: "로그인",
  },
  en: {
    title: "Privacy policy",
    intro:
      "AI Workspace answers questions about your company documents, searches them and helps with tasks (email and calendar drafts). This page explains what we store, why, for how long, who processes it, and how to delete it.",
    updated: "Last updated: December 2026",
    sections: [
      {
        title: "1. What we collect and why",
        items: [
          "Account: email, name, company name, role (admin/member). Used to log you in and to control access by company and team.",
          "Documents: the original files, the extracted text, search pieces (chunks) and their vectors. Used for answers and search; only members of the same team can see them.",
          "Meetings: the recording, the transcript (what was said and by which speaker), minutes, action items, participants' names, and who confirmed the consent of all participants and when. Used to write the minutes and for search; only members of the same team can see them (a private meeting: only its creator).",
          "Conversations: questions, AI answers, cited sources and your feedback (thumbs up/down). Used to show your history and to improve quality.",
          "AI task history: task steps, approval requests (email and calendar drafts), your decisions and generated reports. Kept so that only actions a person approved are carried out.",
          "Security log: events such as rate-limit bursts, blocked recipients and suspicious documents. Emails and phone numbers are masked; only admins can read it.",
          "Activity log: members' sign-ups, logins, logouts and account deletions, failed sign-up and login attempts with the reason, whether a sign-up key was delivered, and the browser and device type. Only the admins of that company see it; it is used to check account security. Addresses of people who are not members are masked, and no IP address or location is stored in it.",
          "Lease contract checker (public page, no login): the contract pictures and the property registry are processed in memory and never stored. Only usage counts are kept (date, type, duration), never the content, the address or who used it. A report is stored only when a logged-in user clicks 'Save to my documents', as a private document.",
          "Resume check (public page /career, no login): resumes, cover letters, job postings and portfolios are processed in memory and never stored. Only usage counts are kept (date, type, duration). A report is stored only when a logged-in user clicks 'Save to my documents', as a private document.",
          "Hiring tool (company workspace): the uploaded resume files are not stored. We store the text without name, contact data, age, sex, marital status, family, region of origin and school names, plus the score, the AI summary and interview questions. Name, contact data and links are kept separately; opening them is logged. Only admins and members with the hiring permission have access.",
          "Request counters: short-lived counters against abuse. Before login we store a hash of the IP address, never the address itself.",
        ],
      },
      {
        title: "2. How long we keep it",
        items: [
          "Account, documents and conversations: until you delete them or delete your account or company.",
          "Admins can set a retention period that deletes old conversations (default: off).",
          "Meeting recordings: 30 days after the upload (default) they can no longer be played and the file is deleted. The transcript and minutes stay until the meeting is deleted.",
          "Activity log: deleted after 90 days.",
          "Applicants: deleted automatically 180 days (default) after the job opening is closed. The hiring team can delete an applicant or an opening earlier.",
          "Answer cache: up to 7 days. Approval requests: expire after 30 minutes. Request counters: cleaned up after their short window.",
          "Server logs never contain questions, document text or email bodies (only sizes and IDs).",
        ],
      },
      {
        title: "3. AI providers (processing outside Korea)",
        items: [
          "Hosting: the database, login and uploaded files are on Supabase (Seoul region), the API server on Google Cloud Run (Seoul region), and the web pages on Vercel.",
          "Sending email: confirmation mails, employee sign-up keys and emails you approved may be sent through Gmail (Google, USA), which receives the recipient's address and the message.",
          "Google Gemini (USA): answers, query rewriting, ranking search results, document vectors (embeddings), reading scanned PDFs.",
          "Groq (USA): the backup answer model when Gemini is unavailable, and the prompt-injection check of documents (Llama Prompt Guard).",
          "Meeting recordings: the audio is sent to Groq (Whisper) to turn speech into text and to Google Gemini to tell the speakers apart. The whole transcript is sent to Gemini (or Groq as a backup) to write the minutes.",
          "Lease contract checker: the pictures you covered in your browser go to Google Gemini (the originals never leave your device). Parts of the text may go to Groq for the injection check and as a backup for explanations. To find sale prices, the address goes to the government address service (juso.go.kr), and the district code and month to the public data portal (data.go.kr). Cloudflare Turnstile does the bot check.",
          "Resume check and hiring tool: text without names, contact data, addresses, birth dates, resident registration numbers and family details goes to Google Gemini (or Groq as a backup). The hiring tool also removes sex, region of origin and school names. Screenshots of a job posting and PDF portfolios go to Gemini as pictures. Portfolio links: our server reads public pages only (GitHub included).",
          "The document pieces relevant to a question are sent to these services to write the answer; whole documents are not sent at once.",
          "Important: this demo uses the providers' FREE tiers. On free tiers a provider may use what you send to improve its services, and people may review it. Upload sample or demo documents and recordings only: no real company documents or meetings and nothing with personal data (resident registration numbers, health data, etc.).",
          "Monitoring (Langfuse) receives only metadata such as model names, token counts and latency, never questions or document text.",
        ],
      },
      {
        title: "4. Deleting data and your rights",
        items: [
          "Delete single conversations in the chat, and documents in their team (the stored original file is deleted too).",
          "A meeting can be deleted by its creator or an admin: the recording, transcript, minutes and action items are all deleted. Participants can ask the creator or an admin to delete it.",
          "Delete your account: user menu (top right) → 'Delete my account'. Your conversations, feedback, AI task history, profile and login are deleted. Team documents stay with the team and show the uploader as 'deleted user'.",
          "Delete the company (admins): Teams → Danger zone → 'Delete the company workspace'. Every member, document, stored file and conversation is deleted.",
          "To see, correct, delete or stop the processing of your data, ask your workspace admin or use the features above.",
        ],
      },
      {
        title: "5. How we protect it",
        items: [
          "Every row is isolated by company and team with row-level security (RLS): other companies and teams cannot see it.",
          "The AI never sends an email or creates an event without your approval, and only to members of your company.",
          "A recording can only be uploaded or started after confirming that all participants agreed, and the microphone works only on the new-meeting page.",
          "Uploaded documents are checked for text that tries to instruct the AI (prompt injection); suspicious documents are marked.",
        ],
      },
    ],
    back: "Back",
    login: "Log in",
  },
};

export default function PrivacyPage() {
  const { locale } = useI18n();
  const policy = POLICY[locale];
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-6 p-6 sm:p-10">
      <header className="flex flex-col gap-2">
        <h1 className="text-3xl font-semibold">{policy.title}</h1>
        <p className="text-muted-foreground">{policy.intro}</p>
        <p className="text-xs text-muted-foreground">{policy.updated}</p>
      </header>
      {policy.sections.map((section) => (
        <section key={section.title} className="flex flex-col gap-2">
          <h2 className="text-lg font-semibold">{section.title}</h2>
          <ul className="flex list-disc flex-col gap-1.5 pl-5 text-sm leading-relaxed">
            {section.items.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </section>
      ))}
      <nav className="flex gap-4 text-sm">
        <Link href="/workspace" className="underline">
          {policy.back}
        </Link>
        <Link href="/login" className="underline">
          {policy.login}
        </Link>
      </nav>
    </main>
  );
}

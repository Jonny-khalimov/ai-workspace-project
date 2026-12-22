/** Korean UI text, "landing" part: the home page (/) only. */
export const landing = {
  landing: {
    hero: {
      eyebrow: "한국어 업무를 위한 AI 워크스페이스",
      title: "문서·회의·계약서, 근거와 함께 답하는 AI",
      subtitle:
        "사내 문서에 출처를 달아 답하고, 회의 녹음을 회의록과 할 일로 정리합니다. 이력서와 전세 계약서는 로그인 없이 바로 확인해 보세요.",
      noLogin: "로그인 없이",
      career: { title: "이력서 분석하기 →", body: "채용공고와 비교해 강점, 부족한 점, 예상 면접 질문을 정리합니다." },
      lease: { title: "계약서 확인하기 →", body: "전세·월세 계약서의 위험 신호와 실거래가 기준 전세가율을 확인합니다." },
    },
    products: {
      title: "하나의 AI 코어, 다섯 가지 도구",
      subtitle: "검색, 문서 처리, 에이전트, 모니터링을 공유하는 하나의 백엔드 위에 만들었습니다.",
      public: "로그인 없이",
      team: "팀 워크스페이스",
      documents: { name: "문서 어시스턴트", body: "PDF·DOCX·HWP 문서를 검색하고, 답변마다 출처 문단을 확인합니다." },
      meetings: { name: "회의 어시스턴트", body: "회의 녹음을 한국어 회의록과 담당자별 할 일로 정리합니다." },
      lease: { name: "전세·월세 계약 점검", body: "계약서를 읽고 위험 조항, 확인할 서류, 실거래가 기준 전세가율을 보여 줍니다." },
      career: { name: "커리어 어시스턴트", body: "이력서와 채용공고를 비교하고 포트폴리오 피드백과 면접 질문을 만듭니다." },
      hiring: { name: "채용", body: "직무 기준으로 지원자를 비교합니다. 직무와 무관한 조건은 제외하고, 결정은 사람이 합니다." },
      preview: {
        label: "{name} 화면 예시",
        documents: {
          question: "연차는 며칠인가요?",
          answer: "1년 이상 근무하면 15일의 유급휴가가 주어집니다",
          answer2: "3년 이상 근무하면 2년마다 1일이 늘어납니다",
          source: "취업규칙.pdf · 제13조 연차휴가",
          input: "팀 문서에 질문하세요",
        },
        meetings: {
          title: "주간 회의 · 12월 10일",
          decision: "결정: 신규 온보딩 문서를 이번 주에 배포",
          task1: "온보딩 문서 최종 검토",
          task2: "고객 피드백 정리",
          owner1: "김",
          owner2: "이",
          due1: "금요일",
          due2: "다음 주",
        },
        lease: {
          ratio: "전세가율",
          caution: "주의",
          scaleLow: "안전",
          scaleHigh: "위험",
          note: "최근 실거래가 3건 기준",
        },
        career: {
          score: "적합도",
          points: "점",
          matched: "충족",
          missing: "보완 필요",
        },
        hiring: {
          applicant: "지원자 {n}",
          score: "점수",
          stage: "단계",
          screen: "서류 통과",
          review: "검토 중",
          blind: "이름·나이·성별 가림",
        },
      },
    },
    how: {
      title: "이렇게 작동합니다",
      steps: {
        upload: { title: "올리기", body: "문서, 회의 녹음, 이력서, 계약서 사진을 올립니다." },
        analyze: { title: "분석하기", body: "한국어에 맞춘 검색과 AI가 내용을 읽고 근거를 찾습니다." },
        verify: { title: "확인하기", body: "모든 답변에 출처가 표시되어 직접 검증할 수 있습니다." },
      },
    },
    trust: {
      title: "개인정보는 꼭 필요한 만큼만",
      anonymous: {
        title: "익명 파일은 저장하지 않습니다",
        body: "로그인 없이 올린 이력서와 계약서는 서버 메모리에서만 처리하고 저장하지 않습니다. 개인정보는 올리기 전에 가릴 수 있습니다.",
      },
      pipa: {
        title: "개인정보 보호법(PIPA) 기준",
        body: "수집하는 항목과 보관 기간을 개인정보 처리방침에 공개하고, 계정을 삭제하면 개인 데이터도 함께 삭제합니다.",
      },
      blind: {
        title: "블라인드 채용",
        body: "나이, 성별, 출신지처럼 직무와 무관한 조건은 평가 기준에서 제외합니다. AI는 비교만 돕고, 결정은 사람이 합니다.",
      },
    },
  },
} as const;

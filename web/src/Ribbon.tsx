export function Mark() {
  return (
    <img
      className="sova-mark"
      src="/sova.jpg"
      alt=""
      aria-hidden="true"
      draggable={false}
    />
  );
}

export function WelcomeArt() {
  return (
    <div className="welcome-art" aria-hidden="true">
      <svg viewBox="0 0 288 202" fill="none">
        <defs>
          <radialGradient id="mist">
            <stop stopColor="#52caff" stopOpacity=".34" />
            <stop offset="1" stopColor="#52caff" stopOpacity="0" />
          </radialGradient>
          <linearGradient id="chip" x2=".6" y2="1">
            <stop stopColor="#84ffdc" />
            <stop offset="1" stopColor="#00b6a7" />
          </linearGradient>
          <linearGradient id="chip2" x2=".6" y2="1">
            <stop stopColor="#92dcff" />
            <stop offset="1" stopColor="#1683ff" />
          </linearGradient>
        </defs>
        <ellipse cx="145" cy="104" rx="136" ry="101" fill="url(#mist)" />
        <g stroke="currentColor" opacity=".2" transform="rotate(-22 144 99)">
          <ellipse cx="144" cy="99" rx="141" ry="57" />
          <ellipse
            cx="144"
            cy="99"
            rx="122"
            ry="80"
            strokeDasharray="2 7"
            strokeLinecap="round"
          />
        </g>
        <g transform="translate(57 60) rotate(-17)">
          <rect
            x="-18"
            y="-18"
            width="36"
            height="36"
            rx="12"
            fill="url(#chip2)"
          />
          <path
            d="M-9-6H9M-9 0H9M-9 6H2"
            stroke="white"
            strokeWidth="3"
            strokeLinecap="round"
          />
        </g>
        <g transform="translate(228 132) rotate(12)">
          <circle r="19" fill="url(#chip)" />
          <path
            d="m-9 0 6 6 12-13"
            stroke="white"
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth="4"
          />
        </g>
        <path
          d="M217 26q1 11 12 12-11 1-12 12-1-11-12-12 11-1 12-12M47 125q1 9 10 10-9 1-10 10-1-9-10-10 9-1 10-10"
          fill="#249dff"
        />
        <circle cx="238" cy="73" r="4" fill="#54d6ee" />
        <circle cx="89" cy="164" r="4" fill="#32cbaa" />
      </svg>
      <Mark />
    </div>
  );
}

export function ReportArt() {
  return (
    <svg
      className="report-art"
      viewBox="0 0 168 104"
      aria-hidden="true"
      fill="none"
    >
      <defs>
        <linearGradient id="page" x1=".2" y1=".1" x2=".8" y2="1">
          <stop stopColor="#f3ffff" />
          <stop offset=".32" stopColor="#bafcff" />
          <stop offset=".76" stopColor="#54d7fb" />
          <stop offset="1" stopColor="#0898df" />
        </linearGradient>
        <linearGradient id="fold" x2=".4" y2="1">
          <stop stopColor="#50d9ff" />
          <stop offset=".9" stopColor="white" />
        </linearGradient>
        <linearGradient id="seal" x1=".3" y1="0" x2=".6" y2="1">
          <stop stopColor="#a5ffdf" />
          <stop offset=".5" stopColor="#28e7ac" />
          <stop offset="1" stopColor="#00a792" />
        </linearGradient>
        <linearGradient id="glass" x2=".9" y2=".6">
          <stop stopColor="#f5ffff" />
          <stop offset=".5" stopColor="#83e9ff" />
          <stop offset="1" stopColor="#0ca2ef" />
        </linearGradient>
      </defs>
      <g transform="rotate(-34 93 58)" stroke="#97faff">
        <ellipse cx="93" cy="58" rx="108" ry="37" opacity=".22" />
        <ellipse cx="93" cy="58" rx="115" ry="45" opacity=".12" />
      </g>
      <g transform="translate(64 24) rotate(-18 24 31)">
        <rect
          width="52"
          height="64"
          rx="9"
          fill="#056aaf"
          stroke="#41d1ff"
          strokeWidth="2"
        />
        <rect
          y="-4"
          width="52"
          height="65"
          rx="9"
          fill="url(#glass)"
          fillOpacity=".45"
          stroke="#68f7ff"
        />
      </g>
      <g transform="translate(67 10) rotate(12 27 35)">
        <path
          d="M9 5H37L57 23V65Q57 74 48 74H9Q0 74 0 65V14Q0 5 9 5Z"
          fill="#0072ba"
          stroke="#62eaff"
          strokeWidth="1.4"
        />
        <path
          d="M9 1H36L57 21V61Q57 70 48 70H9Q0 70 0 61V10Q0 1 9 1Z"
          fill="url(#page)"
          stroke="url(#fold)"
          strokeWidth="2"
        />
        <path d="M35 2L33 18Q33 26 41 26L56 22" fill="#0c91ca" opacity=".45" />
        <path
          d="M36 1V14Q36 21 43 21H57Z"
          fill="url(#fold)"
          stroke="white"
          strokeLinejoin="round"
        />
        <path
          d="M12 19H24M12 31H43M12 41H38M12 51H27"
          stroke="#0a70b2"
          strokeWidth="4"
          strokeLinecap="round"
          opacity=".65"
        />
        <path d="M1 55L47 12L37 1H28L1 28Z" fill="white" opacity=".2" />
      </g>
      <g transform="rotate(-12 116 70)">
        <circle
          cx="115"
          cy="73"
          r="22.5"
          fill="#007b86"
          stroke="#25d7bc"
          strokeWidth="2"
        />
        <circle
          cx="117"
          cy="69"
          r="21.5"
          fill="url(#seal)"
          stroke="#afffe4"
          strokeWidth="2"
        />
        <circle cx="117" cy="69" r="18.2" stroke="white" opacity=".38" />
        <path
          d="M107 70L114 77L127 63"
          stroke="#038675"
          strokeWidth="5.6"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <path
          d="M107 68L114 75L127 61"
          stroke="white"
          strokeWidth="5.6"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </g>
      <path
        fill="white"
        d="M40 23q1 8 9 9-8 1-9 9-1-8-9-9 8-1 9-9M145 39q1 6 7 7-6 1-7 7-1-6-7-7 6-1 7-7M47 77q1 5 6 6-5 1-6 6-1-5-6-6 5-1 6-6"
      />
      <circle cx="138" cy="17" r="2" fill="#90ffe7" />
      <circle cx="25" cy="58" r="1.8" fill="#a0ffff" />
    </svg>
  );
}

export function ActionIcon({
  kind,
}: {
  kind: "ask" | "add" | "news" | "schedule";
}) {
  return (
    <svg
      viewBox="0 0 28 28"
      fill="currentColor"
      width="27"
      height="27"
      aria-hidden="true"
    >
      {kind === "ask" ? (
        <>
          <path d="M14 2C6 2 1 7 1 13c0 4 2 7 5 9l-1 4q0 1 1 1l6-3c8 1 15-4 15-11C27 7 22 2 14 2Z" />
          <path
            d="M14 6q.8 6.1 7 7-6.2.9-7 7-.8-6.1-7-7 6.2-.9 7-7"
            fill="var(--card)"
          />
        </>
      ) : kind === "add" ? (
        <>
          <circle cx="14" cy="14" r="12" />
          <path
            d="M8.5 14h11M14 8.5v11"
            stroke="var(--card)"
            strokeWidth="2.4"
            strokeLinecap="round"
          />
        </>
      ) : kind === "schedule" ? (
        <>
          <rect x="2" y="5" width="24" height="21" rx="5" />
          <path
            d="M8 3v4M20 3v4"
            stroke="currentColor"
            strokeWidth="3"
            strokeLinecap="round"
          />
          <path
            d="M2 10h24M9 17l3 3 7-6"
            stroke="var(--card)"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </>
      ) : (
        <>
          <path d="M2 6q0-3 3-3h14q3 0 3 3v15q0 2 2 3H6q-4 0-4-4ZM24 9h1q2 0 2 2v10q-3 3-3-1Z" />
          <path
            d="M7 9h10M7 14h10M7 19h6"
            stroke="var(--card)"
            strokeWidth="2"
            strokeLinecap="round"
          />
        </>
      )}
    </svg>
  );
}

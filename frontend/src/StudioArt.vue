<template>
  <svg class="studio-art" viewBox="0 0 540 428" fill="none" aria-hidden="true">
    <defs>
      <linearGradient id="sky" x1="0" y1="0" x2="0.3" y2="1">
        <stop stop-color="#7163E8"/><stop offset=".38" stop-color="#CEACFF"/>
        <stop offset=".65" stop-color="#FFB795"/><stop offset="1" stop-color="#F98791"/>
      </linearGradient>
      <linearGradient id="mount" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#784FDE"/><stop offset="1" stop-color="#422975"/></linearGradient>
      <linearGradient id="front" x1="0" y1="0" x2=".74" y2="1"><stop stop-color="#C6AEFF"/><stop offset=".5" stop-color="#906BFF"/><stop offset="1" stop-color="#6540DD"/></linearGradient>
      <linearGradient id="glass" x1=".1" y1="0" x2=".8" y2="1"><stop stop-color="white" stop-opacity=".36"/><stop offset=".48" stop-color="white" stop-opacity=".07"/><stop offset="1" stop-color="#5436B6" stop-opacity=".3"/></linearGradient>
      <linearGradient id="record" x1="0" y1="0" x2="1" y2=".9"><stop stop-color="#130F25"/><stop offset=".24" stop-color="#342F4C"/><stop offset=".38" stop-color="#685D85"/><stop offset=".51" stop-color="#1B162F"/><stop offset=".86" stop-color="#282139"/><stop offset="1" stop-color="#55476E"/></linearGradient>
      <linearGradient id="lime" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#F5FFCC"/><stop offset="1" stop-color="#BBE979"/></linearGradient>
      <clipPath id="scene"><rect x="0" y="0" width="210" height="244" rx="24"/></clipPath>
      <filter id="depth" x="-60%" y="-60%" width="220%" height="240%"><feDropShadow dx="1" dy="20" stdDeviation="16" flood-color="#0C081E" flood-opacity=".42"/></filter>
      <filter id="soft"><feGaussianBlur stdDeviation="23"/></filter>
    </defs>
    <ellipse cx="253" cy="357" rx="143" ry="25" fill="#180D48" opacity=".48" filter="url(#soft)"/>
    <ellipse cx="272" cy="215" rx="245" ry="103" transform="rotate(-18 272 215)" stroke="#A796FF" stroke-width="1" opacity=".25"/>
    <ellipse cx="273" cy="218" rx="246" ry="99" transform="rotate(23 273 218)" stroke="#CFBFFC" stroke-width="1" opacity=".18"/>
    <g transform="translate(66 99) rotate(-13 105 122)" filter="url(#depth)">
      <rect x="-7" y="-7" width="224" height="258" rx="29" fill="#EBE4FF"/>
      <g clip-path="url(#scene)">
        <rect width="210" height="244" fill="url(#sky)"/>
        <circle cx="71" cy="99" r="40" fill="#FFEECA"/>
        <path d="M-4 137 26 125 51 137 88 115 131 133 176 100 215 115V203H-4Z" fill="#CF7CA9"/>
        <path d="M-6 164 24 153 80 158 130 132 164 144 214 133V236H-6Z" fill="#975CBB"/>
        <path d="M0 202 28 179 51 171 73 155 95 162 145 142 164 161 230 142V245H0Z" fill="url(#mount)"/>
        <path d="M0 201q61-19 77-6t33-6l31-17 94 12v74H0Z" fill="#422564"/>
        <path d="M127 45q8-2 13 2 3-8 12-10m-37 24q6-1 9 2 3-6 9-7" stroke="#FFF" stroke-width="2" stroke-linecap="round"/>
      </g>
    </g>
    <g transform="translate(368 175)" filter="url(#depth)">
      <circle r="121" fill="url(#record)" stroke="#9386AF" stroke-width="2"/>
      <circle v-for="n in 24" :key="n" :r="44+3*n" fill="none" stroke="#CDC1F3" :opacity="n%4===0?.21:.11"/>
      <path d="M-84-78A115 115 0 0 1 4-114M106 41a114 114 0 0 1-64 65" stroke="#FBF9FF" opacity=".42" stroke-width="2"/>
      <circle r="42" fill="url(#lime)"/><circle r="31" stroke="#5F7041" opacity=".32"/><circle r="7" fill="#191329"/>
      <path d="m-17-22 31 4m-23 39 15 2" stroke="#525137" stroke-width="3" stroke-linecap="round" opacity=".6"/>
    </g>
    <g transform="translate(165 175) rotate(8 136 88)" filter="url(#depth)">
      <rect x="1" y="6" width="272" height="184" rx="30" fill="#5D40D4"/>
      <rect width="272" height="184" rx="30" fill="url(#front)" stroke="#D3BDFF" stroke-width="2"/>
      <rect x="11" y="11" width="250" height="162" rx="21" fill="url(#glass)" stroke="white" stroke-opacity=".22"/>
      <circle cx="136" cy="83" r="40" fill="white" fill-opacity=".15" stroke="#fff" stroke-opacity=".45" stroke-width="1.5"/>
      <path d="M126 64q-5-3-5 4v30q0 7 6 4l29-16q6-3 0-7Z" fill="white"/>
      <rect x="32" y="145" width="208" height="4" rx="2" fill="#25156E" opacity=".45"/>
      <rect x="32" y="145" width="79" height="4" rx="2" fill="white"/>
      <circle cx="111" cy="147" r="6" fill="white"/>
    </g>
    <g fill="url(#lime)">
      <path d="M290 29q3 23 21 25-19 4-21 23-3-20-21-23 19-3 21-25Z"/>
      <path d="M75 269q3 34 32 37-29 5-32 37-4-32-32-37 29-4 32-37Z"/>
      <circle cx="460" cy="331" r="6"/>
    </g>
    <path d="M456 51q2 20 18 23-16 2-18 22-3-20-19-22 16-3 19-23Z" fill="#E7DAFF"/>
    <circle cx="131" cy="44" r="4" fill="#CBB4FF"/><circle cx="464" cy="350" r="2" fill="#CBB4FF"/>
  </svg>
</template>

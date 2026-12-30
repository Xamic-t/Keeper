/**
 * 图标库：1.6px 线性、圆端点，与 docs/design/redesign-preview-v6.html 的 ICONS 完全对齐。
 * 使用结构化原语数组渲染（不用 v-html，严格遵守 v-html 单一出口约束）。
 */
export interface SvgPrimitive {
  tag: 'path' | 'circle' | 'rect'
  attrs: Record<string, string | number>
}

export const ICONS = {
  chat: [
    {
      tag: 'path',
      attrs: {
        d: 'M5 5.5h14A1.5 1.5 0 0 1 20.5 7v8.5A1.5 1.5 0 0 1 19 17h-8.5L6 20.5V17H5a1.5 1.5 0 0 1-1.5-1.5V7A1.5 1.5 0 0 1 5 5.5z',
      },
    },
  ],
  today: [
    { tag: 'circle', attrs: { cx: 12, cy: 12, r: 8.25 } },
    { tag: 'path', attrs: { d: 'M12 7.5V12l3 2' } },
  ],
  persons: [
    { tag: 'circle', attrs: { cx: 12, cy: 8.5, r: 3.5 } },
    { tag: 'path', attrs: { d: 'M5 19.5c1.2-3.3 3.8-5 7-5s5.8 1.7 7 5' } },
  ],
  calendar: [
    { tag: 'rect', attrs: { x: 4, y: 5.5, width: 16, height: 14.5, rx: 2.2 } },
    { tag: 'path', attrs: { d: 'M4 10h16M8.5 3.5v4M15.5 3.5v4' } },
  ],
  ledger: [
    { tag: 'path', attrs: { d: 'M6.5 3.75h11v16.5l-2.75-1.6-2.75 1.6-2.75-1.6-2.75 1.6z' } },
    { tag: 'path', attrs: { d: 'M9.25 8.5h5.5M9.25 12h5.5' } },
  ],
  products: [
    { tag: 'path', attrs: { d: 'M12 3.75 19.25 7.75v8.5L12 20.25 4.75 16.25v-8.5z' } },
    { tag: 'path', attrs: { d: 'M4.75 7.75 12 11.75l7.25-4M12 11.75v8.5' } },
  ],
  plus: [{ tag: 'path', attrs: { d: 'M12 5v14M5 12h14' } }],
  up: [{ tag: 'path', attrs: { d: 'M12 19V6M6.5 11.5 12 6l5.5 5.5' } }],
  image: [
    { tag: 'rect', attrs: { x: 3.75, y: 5, width: 16.5, height: 14, rx: 2.2 } },
    { tag: 'circle', attrs: { cx: 9, cy: 10, r: 1.6 } },
    { tag: 'path', attrs: { d: 'm4.5 17 4.5-4 3.5 3 3-2.5 4 3.5' } },
  ],
  back: [{ tag: 'path', attrs: { d: 'M14.5 5.5 8 12l6.5 6.5' } }],
  chev: [{ tag: 'path', attrs: { d: 'm9.5 6 6 6-6 6' } }],
  down: [{ tag: 'path', attrs: { d: 'm6 9.5 6 6 6-6' } }],
  more: [
    { tag: 'circle', attrs: { cx: 6, cy: 12, r: 1.2, fill: 'currentColor', stroke: 'none' } },
    { tag: 'circle', attrs: { cx: 12, cy: 12, r: 1.2, fill: 'currentColor', stroke: 'none' } },
    { tag: 'circle', attrs: { cx: 18, cy: 12, r: 1.2, fill: 'currentColor', stroke: 'none' } },
  ],
  check: [{ tag: 'path', attrs: { d: 'm5.5 12.5 4 4 9-9.5' } }],
  x: [{ tag: 'path', attrs: { d: 'M6.5 6.5l11 11M17.5 6.5l-11 11' } }],
  edit: [
    { tag: 'path', attrs: { d: 'M14.5 5.5 18.5 9.5 9 19H5v-4z' } },
    { tag: 'path', attrs: { d: 'm12.5 7.5 4 4' } },
  ],
  copy: [
    { tag: 'rect', attrs: { x: 8.5, y: 8.5, width: 11, height: 11, rx: 2 } },
    {
      tag: 'path',
      attrs: { d: 'M15.5 8.5V6a1.5 1.5 0 0 0-1.5-1.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5' },
    },
  ],
  bell: [
    { tag: 'path', attrs: { d: 'M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 1.5h-14z' } },
    { tag: 'path', attrs: { d: 'M10 20h4' } },
  ],
  search: [
    { tag: 'circle', attrs: { cx: 11, cy: 11, r: 6.25 } },
    { tag: 'path', attrs: { d: 'm16 16 4 4' } },
  ],
  refresh: [
    { tag: 'path', attrs: { d: 'M19 12a7 7 0 1 1-2.05-4.95' } },
    { tag: 'path', attrs: { d: 'M19 4.5v3.5h-3.5' } },
  ],
  pin: [
    { tag: 'path', attrs: { d: 'M9 4.5h6l-1 5 3 3H7l3-3z' } },
    { tag: 'path', attrs: { d: 'M12 12.5v7' } },
  ],
  todo: [
    { tag: 'rect', attrs: { x: 4.5, y: 4.5, width: 15, height: 15, rx: 3 } },
    { tag: 'path', attrs: { d: 'm8.5 12 2.5 2.5 4.5-5' } },
  ],
  person: [
    { tag: 'circle', attrs: { cx: 12, cy: 9, r: 3.25 } },
    { tag: 'path', attrs: { d: 'M6.5 18.5c1-2.6 3-4 5.5-4s4.5 1.4 5.5 4' } },
  ],
  warn: [
    { tag: 'path', attrs: { d: 'M12 4.5 20.5 19h-17z' } },
    { tag: 'path', attrs: { d: 'M12 10v4M12 16.6v.4' } },
  ],
  new: [
    { tag: 'path', attrs: { d: 'M12 20h8' } },
    { tag: 'path', attrs: { d: 'M15.5 4.5l4 4L9 19H5v-4z' } },
  ],
  gear: [
    { tag: 'circle', attrs: { cx: 12, cy: 12, r: 3 } },
    {
      tag: 'path',
      attrs: {
        d: 'M12 3.5v2.2M12 18.3v2.2M3.5 12h2.2M18.3 12h2.2M6 6l1.55 1.55M16.45 16.45 18 18M6 18l1.55-1.55M16.45 7.55 18 6',
      },
    },
  ],
  photos: [
    { tag: 'rect', attrs: { x: 7, y: 7, width: 13, height: 13, rx: 2.2 } },
    { tag: 'path', attrs: { d: 'M4 16V6a2 2 0 0 1 2-2h10' } },
    { tag: 'path', attrs: { d: 'm8 17.5 3.5-3 2.5 2 2-1.5 3 2.5' } },
  ],
  trash: [
    { tag: 'path', attrs: { d: 'M5 7h14' } },
    { tag: 'path', attrs: { d: 'M9 7V5.5A1.5 1.5 0 0 1 10.5 4h3A1.5 1.5 0 0 1 15 5.5V7' } },
    { tag: 'path', attrs: { d: 'M7 7l1 12.5A1.5 1.5 0 0 0 9.5 21h5a1.5 1.5 0 0 0 1.5-1.5L17 7' } },
  ],
  download: [
    { tag: 'path', attrs: { d: 'M12 4v11M7.5 10.5 12 15l4.5-4.5' } },
    { tag: 'path', attrs: { d: 'M5 19h14' } },
  ],
  logout: [
    { tag: 'path', attrs: { d: 'M10 5H6a1.5 1.5 0 0 0-1.5 1.5v11A1.5 1.5 0 0 0 6 19h4' } },
    { tag: 'path', attrs: { d: 'M14 8.5 18.5 12 14 15.5M18 12H9' } },
  ],
  shield: [{ tag: 'path', attrs: { d: 'M12 3.5 5 6.5v5.5c0 4.2 3 7.5 7 8.5 4-1 7-4.3 7-8.5V6.5z' } }],
  mic: [
    { tag: 'rect', attrs: { x: 9, y: 4, width: 6, height: 10, rx: 3 } },
    { tag: 'path', attrs: { d: 'M6.5 11.5a5.5 5.5 0 0 0 11 0M12 17v3.5M9 20.5h6' } },
  ],
  thumbsDown: [
    {
      tag: 'path',
      attrs: {
        d: 'M17 4h2.2A1.3 1.3 0 0 1 20.5 5.3v6.4A1.3 1.3 0 0 1 19.2 13H17M17 13l-3.6 6.4a1.4 1.4 0 0 1-2.6-.7V15H6.2a2 2 0 0 1-1.95-2.43l1.2-5.6A2 2 0 0 1 7.4 5.4H17z',
      },
    },
  ],
  undo: [
    { tag: 'path', attrs: { d: 'M6.5 9.5H14a4.5 4.5 0 0 1 0 9h-2.5' } },
    { tag: 'path', attrs: { d: 'M9.5 6 6 9.5 9.5 13' } },
  ],
  sun: [
    { tag: 'circle', attrs: { cx: 12, cy: 12, r: 4 } },
    {
      tag: 'path',
      attrs: {
        d: 'M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M5.6 18.4 7 17M17 7l1.4-1.4',
      },
    },
  ],
  moon: [
    { tag: 'path', attrs: { d: 'M19 14.5A7.5 7.5 0 0 1 9.5 5a7.5 7.5 0 1 0 9.5 9.5z' } },
  ],
  lock: [
    { tag: 'rect', attrs: { x: 5.5, y: 11, width: 13, height: 9, rx: 2 } },
    { tag: 'path', attrs: { d: 'M8.5 11V8a3.5 3.5 0 0 1 7 0v3' } },
  ],
  eye: [
    { tag: 'path', attrs: { d: 'M2.5 12S6 6 12 6s9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6z' } },
    { tag: 'circle', attrs: { cx: 12, cy: 12, r: 2.5 } },
  ],
  user: [
    { tag: 'circle', attrs: { cx: 12, cy: 12, r: 8.75 } },
    { tag: 'circle', attrs: { cx: 12, cy: 9.5, r: 2.75 } },
    { tag: 'path', attrs: { d: 'M6.8 18.4c1.1-2.3 3-3.4 5.2-3.4s4.1 1.1 5.2 3.4' } },
  ],
  sliders: [
    { tag: 'path', attrs: { d: 'M4 7h3M11 7h9M4 12h9M17 12h3M4 17h5M13 17h7' } },
    { tag: 'circle', attrs: { cx: 9, cy: 7, r: 2 } },
    { tag: 'circle', attrs: { cx: 15, cy: 12, r: 2 } },
    { tag: 'circle', attrs: { cx: 11, cy: 17, r: 2 } },
  ],
  'chevron-right': [{ tag: 'path', attrs: { d: 'm9.5 6 6 6-6 6' } }],
  archive: [
    { tag: 'rect', attrs: { x: 3.5, y: 4.5, width: 17, height: 4, rx: 1.2 } },
    { tag: 'path', attrs: { d: 'M5 8.5v9.5a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8.5' } },
    { tag: 'path', attrs: { d: 'M10 12.5h4' } },
  ],
  sparkles: [
    { tag: 'path', attrs: { d: 'M12 3.5 13.6 8.4 18.5 10 13.6 11.6 12 16.5 10.4 11.6 5.5 10 10.4 8.4z' } },
    { tag: 'path', attrs: { d: 'M18.5 15.5v3M17 17h3M6 16v2.5M4.75 17.25h2.5' } },
  ],
} as const satisfies Record<string, readonly SvgPrimitive[]>

export type IconName = keyof typeof ICONS

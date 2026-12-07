import type { GlobalThemeOverrides } from 'naive-ui'

/**
 * Keeper 现有设计令牌 —— 逐条照抄 `frontend/src/styles.css` 的 @theme 块。
 * 这里一个色值都不许"顺手优化"：组件库必须长成 Keeper 原本的样子，
 * 见 `ARCHITECTURE §7.6.2` 落地约束 2（主题只在这一处定义）。
 * 移植自在隔离 demo 里已验证过的 `naive-ui-demo/src/theme.ts`。
 */
export const tokens = {
  bg: '#faf7f2',
  bgAlt: '#f5f0e8',
  surface: '#ffffff',
  border: '#eae2d6',
  borderStrong: '#dcd2c2',
  ink: '#2b2622',
  inkSoft: '#6f675e',
  accent: '#d9694a',
  accentSoft: '#fbeae4',
  accentDeep: '#b9502f',
  success: '#5b8c6e',
  successSoft: '#e8f1ea',
  warn: '#c08a2e',
  warnSoft: '#fbf0dd',
  danger: '#c0392b',
  dangerSoft: '#fbe9e7',
  radiusCard: '14px',
  radiusControl: '10px',
  font: "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif",
} as const

/**
 * 用 `as` 而不是 `satisfies`：Naive UI 每个小版本都可能增删主题变量，
 * 断言不会让 demo 因为某个 token 改名就编译不过。
 *
 * 关键点：Naive UI 是 CSS-in-JS，没有全局样式表。
 * 下面全部是"组件自己的变量"，不会去改 body / button / h1 这些原生标签，
 * 所以 Tailwind 4 的 preflight 照常开着也不会互相打架。
 */
export const themeOverrides = {
  common: {
    fontFamily: tokens.font,
    fontSize: '15px',
    fontSizeMedium: '15px',
    fontSizeSmall: '13px',
    lineHeight: '1.6',

    primaryColor: tokens.accent,
    primaryColorHover: tokens.accentDeep,
    primaryColorPressed: tokens.accentDeep,
    primaryColorSuppl: tokens.accent,
    infoColor: tokens.inkSoft,
    successColor: tokens.success,
    successColorHover: tokens.success,
    successColorPressed: tokens.success,
    successColorSuppl: tokens.success,
    warningColor: tokens.warn,
    warningColorHover: tokens.warn,
    warningColorPressed: tokens.warn,
    warningColorSuppl: tokens.warn,
    errorColor: tokens.danger,
    errorColorHover: tokens.danger,
    errorColorPressed: tokens.danger,
    errorColorSuppl: tokens.danger,

    textColorBase: tokens.ink,
    textColor1: tokens.ink,
    textColor2: tokens.inkSoft,
    textColor3: '#9a9187',
    textColorDisabled: '#a89f94',
    placeholderColor: '#a89f94',
    iconColor: tokens.inkSoft,

    baseColor: tokens.surface,
    bodyColor: tokens.bg,
    cardColor: tokens.surface,
    modalColor: tokens.surface,
    popoverColor: tokens.surface,
    tableColor: tokens.surface,
    tableHeaderColor: tokens.bgAlt,
    inputColor: tokens.surface,
    inputColorDisabled: tokens.bgAlt,
    borderColor: tokens.border,
    dividerColor: tokens.border,
    hoverColor: tokens.bgAlt,
    actionColor: tokens.bg,

    borderRadius: tokens.radiusControl,
    borderRadiusSmall: '8px',
    borderRadiusLarge: tokens.radiusCard,
    heightTiny: '26px',
    heightSmall: '32px',
    heightMedium: '38px',
    heightLarge: '42px',
    heightHuge: '48px',
  },
  Card: {
    borderRadius: tokens.radiusCard,
    borderColor: tokens.border,
    color: tokens.surface,
    titleTextColor: tokens.ink,
    titleFontWeight: '600',
    paddingMedium: '16px',
  },
  Button: {
    borderRadiusTiny: '8px',
    borderRadiusSmall: '8px',
    borderRadiusMedium: tokens.radiusControl,
    borderRadiusLarge: tokens.radiusCard,
    textColorPrimary: '#ffffff',
    textColorHoverPrimary: '#ffffff',
    textColorPressedPrimary: '#ffffff',
    textColorFocusPrimary: '#ffffff',
    textColorText: tokens.ink,
    textColorTextHover: tokens.accent,
    textColorGhost: tokens.ink,
    textColorGhostHover: tokens.ink,
    borderGhost: `1px solid ${tokens.borderStrong}`,
    borderHoverGhost: `1px solid ${tokens.borderStrong}`,
    borderPressedGhost: `1px solid ${tokens.borderStrong}`,
  },
  Input: {
    borderRadius: tokens.radiusControl,
    border: `1px solid ${tokens.borderStrong}`,
    borderHover: `1px solid ${tokens.accent}`,
    borderFocus: `1px solid ${tokens.accent}`,
    boxShadowFocus: `0 0 0 3px ${tokens.accentSoft}`,
    color: tokens.surface,
    colorFocus: tokens.surface,
    textColor: tokens.ink,
    caretColor: tokens.accent,
    heightMedium: '38px',
  },
  Tag: {
    borderRadius: '999px',
    color: tokens.bgAlt,
    textColor: tokens.inkSoft,
    border: `1px solid transparent`,
    heightMedium: '22px',
  },
  Select: {
    borderRadius: tokens.radiusControl,
    peers: {
      InternalSelection: {
        border: `1px solid ${tokens.borderStrong}`,
        borderHover: `1px solid ${tokens.accent}`,
        borderFocus: `1px solid ${tokens.accent}`,
        boxShadowFocus: `0 0 0 3px ${tokens.accentSoft}`,
        borderRadius: tokens.radiusControl,
        color: tokens.surface,
        textColor: tokens.ink,
        heightMedium: '38px',
      },
    },
  },
  DatePicker: {
    borderRadius: tokens.radiusControl,
    itemBorderRadius: '8px',
  },
  Menu: {
    color: 'transparent',
    itemColorActive: tokens.surface,
    itemColorActiveHover: tokens.surface,
    itemTextColor: tokens.inkSoft,
    itemTextColorHover: tokens.ink,
    itemTextColorActive: tokens.ink,
    itemTextColorActiveHover: tokens.ink,
    itemIconColor: tokens.inkSoft,
    itemIconColorHover: tokens.ink,
    itemIconColorActive: tokens.accent,
    itemIconColorActiveHover: tokens.accent,
    itemHeight: '38px',
    borderRadius: '12px',
    fontSize: '14px',
  },
  Message: {
    borderRadius: tokens.radiusControl,
    color: tokens.surface,
    textColor: tokens.ink,
    boxShadow: '0 4px 18px rgb(43 38 34 / 12%)',
  },
  Notification: {
    borderRadius: tokens.radiusCard,
    color: tokens.surface,
    textColor: tokens.ink,
  },
  Alert: {
    borderRadius: tokens.radiusControl,
    titleFontWeight: '600',
  },
  DataTable: {
    borderRadius: tokens.radiusCard,
    borderColor: tokens.border,
    thColor: tokens.bgAlt,
    thTextColor: tokens.inkSoft,
    tdColor: tokens.surface,
    tdTextColor: tokens.ink,
  },
  Empty: {
    textColor: tokens.inkSoft,
    iconColor: tokens.inkSoft,
  },
  Switch: {
    railColorActive: tokens.accent,
  },
  Checkbox: {
    colorChecked: tokens.accent,
    borderChecked: `1px solid ${tokens.accent}`,
    borderRadius: '6px',
  },
  Radio: {
    colorChecked: tokens.accent,
    borderChecked: `1px solid ${tokens.accent}`,
  },
  Slider: {
    fillColor: tokens.accent,
    handleColor: '#ffffff',
  },
  Progress: {
    fillColor: tokens.accent,
  },
  Tabs: {
    barColor: tokens.accent,
    tabTextColorActive: tokens.accent,
    tabTextColorHover: tokens.accent,
  },
} as GlobalThemeOverrides

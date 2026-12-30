# 手机 App 双端打包指南（iOS + Android）

> 适用产品：**向上管理（Akra）**（App ID：`com.akra.app`）
> 原生壳方案：Capacitor（复用同一套 Vue 3 + Tailwind 4 前端产物，原生桥接状态栏、软键盘、触觉反馈、系统分享与安全存储）。

---

## 1. 架构说明：Web 同域 Cookie vs 原生壳 Bearer Token

| 运行形态 | 请求基址 | 鉴权方式 | 存储位置 |
| --- | --- | --- | --- |
| **标准 Web / PWA** | 同源 `/api/...`（`VITE_API_BASE` 留空） | `HttpOnly` Cookie + `X-CSRF-Token` | 浏览器 Cookie |
| **iOS / Android 原生 App** | `VITE_API_BASE=https://your-domain.com` | `Authorization: Bearer <token>` + `X-Client-Platform: mobile` | `@capacitor/preferences`（原生的 UserDefaults / SharedPreferences） |

- `frontend/src/api/client.ts` 统一暴露 `resolveApiUrl()` 与 `getAuthHeaders()`，所有 REST、文件上传、数据导出与对话 SSE 流式请求（`/api/conversation/turn/stream`）均自动复用该鉴权链路。
- 登录/注册时在原生壳内自动附带 `issue_bearer: true` 与 `X-Client-Platform: mobile`，后端签发短期/长期 Bearer Token；当后端返回 `401` 或用户点击退出时，前端立即清除本地 Token 并跳转登录页。

---

## 2. 服务端前置配置（CORS）

原生 WebView 发起跨域请求时的 `Origin` 固定为：
- iOS（WKWebView）：`capacitor://localhost`
- Android（WebView，已启用 `androidScheme: 'https'`）：`https://localhost`（兼容旧版可同时允许 `http://localhost`）

在部署服务器的后端 `.env` 中配置：

```env
CORS_ALLOW_ORIGINS=capacitor://localhost,https://localhost,http://localhost
```

> [!CAUTION]
> **安全提醒**：切勿将 `CORS_ALLOW_ORIGINS` 设为 `*`。请仅列出受信任的 Capacitor 原生 Origin 及你的正式 Web 域名，并确保服务端对外一律走 HTTPS（TLS 1.2+）。

配置修改后重启后端服务（`./deploy.sh` 或 `docker compose restart app`）。

---

## 3. 一键构建与双端同步

### 3.1 配置移动端环境变量

```bash
cd frontend
cp .env.mobile.example .env.mobile
```

编辑 `frontend/.env.mobile`（**不要提交到 git**）：

```env
VITE_API_BASE=https://your-domain.com
```

### 3.2 执行构建与同步

```bash
cd frontend
pnpm install
pnpm build:mobile
```

该命令会依次执行：
1. `vite build --mode mobile`（加载 `.env.mobile` 中的 `VITE_API_BASE`，产出静态资源到 `frontend/dist`）
2. `npx cap sync`（将 `dist/` 与原生插件清单同步到 `frontend/android` 与 `frontend/ios`）

---

## 4. Android 打包（Android Studio → APK / AAB）

### 4.1 环境准备
- 安装 [Android Studio](https://developer.android.com/studio)（含 Android SDK 34+ 与内置 JDK 17/21）。

### 4.2 打开工程并出包

```bash
cd frontend
npx cap open android
```

- **发给朋友 / 自己微信直接安装（`.apk`）**：
  1. 在 Android Studio 顶部菜单选择 `Build → Generate Signed Bundle / APK...`
  2. 选择 **APK** → 新建或选择你的 `.jks` 签名密钥（务必妥善备份密钥与密码）→ 选择 `release` → 完成。
  3. 产物位于 `frontend/android/app/release/app-release.apk`，可直接通过微信文件助手发送到手机安装。
- **上架应用商店（`.aab`）**：
  - 同上流程，第 2 步选择 **Android App Bundle**，产物位于 `frontend/android/app/release/app-release.aab`。

### 4.3 Android 系统分享接收（微信截图 / 文本直接分享到「向上管理」）

在 `frontend/android/app/src/main/AndroidManifest.xml` 的主 `<activity>` 节点内，按需追加系统分享 Intent Filter（允许系统「分享」面板出现「向上管理」）：

```xml
<intent-filter>
  <action android:name="android.intent.action.SEND" />
  <category android:name="android.intent.category.DEFAULT" />
  <data android:mimeType="text/plain" />
</intent-filter>
<intent-filter>
  <action android:name="android.intent.action.SEND" />
  <category android:name="android.intent.category.DEFAULT" />
  <data android:mimeType="image/*" />
</intent-filter>
<intent-filter>
  <action android:name="android.intent.action.SEND_MULTIPLE" />
  <category android:name="android.intent.category.DEFAULT" />
  <data android:mimeType="image/*" />
</intent-filter>
```

深链分享示例：`akra://share?text=...&url=...`，应用冷/热启动时由 `frontend/src/lib/native.ts` 的 `appUrlOpen` 监听器自动转发到首页 4 合 1 输入栏预填。

---

## 5. iOS 真机安装与上架（Xcode）

### 5.1 环境准备
- macOS + 最新版 Xcode（从 Mac App Store 安装）。
- Capacitor 9 已原生默认使用 **Swift Package Manager (`Package.swift`)** 管理 6 个官方插件，无需额外安装 CocoaPods；用 Xcode 打开 `frontend/ios/App/App.xcodeproj` 后会自动解析依赖。

### 5.2 打开工程

```bash
cd frontend
npx cap open ios
```

### 5.3 方案 A：免费 Apple ID 装入自己的 iPhone（7 天个人签名）
1. 在 Xcode 中选中左侧 `App` 工程 → `Signing & Capabilities` → 勾选 **Automatically manage signing**。
2. `Team` 下拉框选择你的个人 Apple ID（如未登录，点 `Add an Account...` 登录免费 Apple ID）。
3. 若提示 `com.akra.app` 已被占用，将 Bundle Identifier 临时改为你独享的后缀（例如 `com.akra.app.yourname`）。
4. 用数据线连接 iPhone，顶部设备栏选中你的 iPhone，点击 **Run (▶)**。
5. 首次在 iPhone 上打开前，前往「设置 → 通用 → VPN 与设备管理」信任你的开发者证书，并开启「隐私与安全性 → 开发者模式」。
6. 注意：免费签名有效期 7 天，到期重新连线点一次 Run 即可续签（本地档案全在服务端，重装不丢数据）。

### 5.4 方案 B：付费 Apple Developer（\$99/年）发 TestFlight / 上架 App Store
1. 加入 Apple Developer Program（\$99/年），在 App Store Connect 创建 `com.akra.app` 应用记录。
2. 在 Xcode 的 `Signing & Capabilities` 选择你的付费 Team。
3. 顶部设备栏选择 **Any iOS Device (arm64)** → 菜单 `Product → Archive`。
4. Archive 完成后点击 **Distribute App → App Store Connect → Upload**，即可发给 TestFlight 内测或提交 App Store 审核。

### 5.5 灵动岛 / 底部安全区与 iOS 快捷指令联动
- `frontend/src/styles/mobile.css` 与 `frontend/capacitor.config.ts` 已启用 `viewport-fit=cover`、`env(safe-area-inset-top/bottom)` 与软键盘 `--kb-inset` 动态抬升，全面兼容灵动岛、刘海屏与底部 Home Indicator。
- **iOS 微信 / 系统分享免装扩展快捷方式**：在 iPhone「快捷指令」App 中新建一条支持「在共享表单中显示」的快捷指令，接收文本后执行「打开 URL：`akra://share?text=<快捷指令输入>`」，即可在微信长按复制或任意网页一键唤起「向上管理」首页 4 合 1 输入栏。

---

## 6. 常见问题排查

| 现象 | 排查要点 |
| --- | --- |
| 登录后立刻跳回登录页 / 接口返回 `401` | 1. 确认 `.env.mobile` 填的是 HTTPS 公网地址且后端可达；2. 确认后端已部署支持 `issue_bearer: true` 与 `Authorization: Bearer` 校验的版本；3. 若服务端重启换了签名密钥，重新登录即可刷新 Token。 |
| 请求被拦或控制台报 `CORS` / `Failed to fetch` | 检查后端 `.env` 的 `CORS_ALLOW_ORIGINS` 是否精确包含 `capacitor://localhost`（iOS）与 `https://localhost`（Android），以及反代（Caddy / Nginx）是否透传了 `Authorization` 和 `OPTIONS` 预检请求。 |
| 手机端弹出软键盘遮挡对话输入框 | 确认 `capacitor.config.ts` 中 `Keyboard.resize` 为 `'none'` 且 `main.ts` 已加载 `styles/mobile.css` 与 `initNativeShell()`（监听键盘事件写入 `--kb-inset`）。 |
| 对话流式回复卡顿或等很久才一次性吐出 | 检查服务端 Caddy / Nginx 反代配置是否关闭了 `/api/conversation/turn/stream` 的响应缓冲（`flush_interval -1` / `proxy_buffering off`），同时确认原生壳发出的 `fetch` 携带了 `Authorization: Bearer`。 |
| Xcode 打开工程后提示依赖未解析 | 确认 Xcode 已联网，点击菜单 `File → Packages → Reset Package Caches` 重新拉取 Capacitor SPM 包即可。 |

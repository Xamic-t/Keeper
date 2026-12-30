import type { CapacitorConfig } from '@capacitor/cli'

import { BRAND_APP_ID, BRAND_NAME_ZH } from './src/config/brand'

const config: CapacitorConfig = {
  appId: BRAND_APP_ID,
  appName: BRAND_NAME_ZH,
  webDir: 'dist',
  server: {
    androidScheme: 'https',
    iosScheme: 'capacitor',
  },
  ios: {
    contentInset: 'automatic',
    backgroundColor: '#F5F5F7',
    scrollEnabled: true,
  },
  android: {
    backgroundColor: '#F5F5F7',
    allowMixedContent: false,
  },
  plugins: {
    SplashScreen: {
      launchAutoHide: false,
      launchShowDuration: 600,
      backgroundColor: '#F5F5F7',
      showSpinner: false,
    },
    StatusBar: {
      overlaysWebView: false,
      style: 'LIGHT',
      backgroundColor: '#F5F5F7',
    },
    Keyboard: {
      resize: 'none',
      resizeOnFullScreen: true,
    },
  },
}

export default config

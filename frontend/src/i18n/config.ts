// frontend/src/i18n/config.ts
import i18n from 'i18next';
import type { BackendModule, ResourceKey } from 'i18next';
import { initReactI18next } from 'react-i18next';
import LanguageDetector from 'i18next-browser-languagedetector';


// Supported languages (6 total - human-reviewed translations)
export const SUPPORTED_LANGUAGES = ['en', 'es', 'ca', 'fr', 'it', 'nl'] as const;
export type SupportedLanguage = typeof SUPPORTED_LANGUAGES[number];

export const LANGUAGE_NAMES: Record<SupportedLanguage, string> = {
  en: 'English',
  es: 'Español',
  ca: 'Català',
  fr: 'Français',
  it: 'Italiano',
  nl: 'Nederlands',
};

// BCP 47 locales for date/number formatting, keyed by UI language.
// Used instead of hardcoded 'en-GB' so "22 July 2026" renders as
// "22 de juliol del 2026" when the app is in Catalan, etc.
const DATE_LOCALES: Record<SupportedLanguage, string> = {
  en: 'en-GB',
  es: 'es-ES',
  ca: 'ca-ES',
  fr: 'fr-FR',
  it: 'it-IT',
  nl: 'nl-NL',
};

/** Current BCP 47 locale for toLocaleDateString / Intl formatters. */
export const uiDateLocale = (): string => {
  const lang = (i18n.language || 'en').split('-')[0] as SupportedLanguage;
  return DATE_LOCALES[lang] || 'en-GB';
};

/**
 * Apply a user's stored profile language to the UI. Called after login /
 * auth restore so `users.language` actually drives the interface instead
 * of silently falling back to English. No-ops on unknown or already-active
 * languages.
 */
export const applyUserLanguage = (lang: string | null | undefined): void => {
  if (!lang) return;
  const code = lang.toLowerCase().split('-')[0] as SupportedLanguage;
  if (!SUPPORTED_LANGUAGES.includes(code)) return;
  if (i18n.language === code) return;
  void i18n.changeLanguage(code);
};

// Each language is its own download (about 350 KB): a visitor gets theirs, and English for any missing text.
const LOCALES: Record<SupportedLanguage, () => Promise<{ default: object }>> = {
  en: () => import('./locales/en.json'),
  es: () => import('./locales/es.json'),
  ca: () => import('./locales/ca.json'),
  fr: () => import('./locales/fr.json'),
  it: () => import('./locales/it.json'),
  nl: () => import('./locales/nl.json'),
};

const localeFiles: BackendModule = {
  type: 'backend',
  init: () => undefined,
  read: (language, _namespace, done) => {
    const load = LOCALES[language as SupportedLanguage];
    if (!load) return done(new Error(`No texts for ${language}`), false);
    load().then((file) => done(null, file.default as ResourceKey), (error) => done(error, false));
  },
};

/** Settles when the texts of the visitor's language are here; main.tsx draws nothing before that. */
export const languageReady = i18n
  .use(localeFiles)
  .use(LanguageDetector)
  .use(initReactI18next)
  .init({
    fallbackLng: 'en',
    supportedLngs: SUPPORTED_LANGUAGES as unknown as string[],

    // Language detection - only from localStorage, not from browser
    detection: {
      order: ['localStorage'],
      caches: ['localStorage'],
      lookupLocalStorage: 'i18nextLng',
    },

    interpolation: {
      escapeValue: false, // React already escapes
    },

    react: {
      useSuspense: false,
      bindI18n: 'languageChanged loaded',
      bindI18nStore: 'added removed',
      transEmptyNodeValue: '',
      transSupportBasicHtmlNodes: true,
      transKeepBasicHtmlNodesFor: ['br', 'strong', 'i', 'p'],
    },
  });

// The page says which language it is in: without this a screen reader reads French text with an English voice.
const setPageLanguage = (language?: string) => {
  if (language && typeof document !== 'undefined') document.documentElement.lang = language;
};
i18n.on('languageChanged', setPageLanguage);
setPageLanguage(i18n.resolvedLanguage || i18n.language);

export default i18n;

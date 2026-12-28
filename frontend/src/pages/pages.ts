// frontend/src/pages/pages.ts
// Every page is its own download: until 28 Dec 2026 a visitor of any page fetched the code of all of them (5.4 MB).
import { lazyPage } from '../utils/lazy_page';

export const LandingPage = lazyPage(() => import('./landing_page').then((m) => m.LandingPage));
export const LoginPage = lazyPage(() => import('./login_page').then((m) => m.LoginPage));
export const SignupPage = lazyPage(() => import('./signup_page').then((m) => m.SignupPage));
export const ForgotPasswordPage = lazyPage(() => import('./forgot_password_page').then((m) => m.ForgotPasswordPage));
export const ResetPasswordPage = lazyPage(() => import('./reset_password_page').then((m) => m.ResetPasswordPage));
export const LinkedInCallback = lazyPage(() => import('./linkedin_callback').then((m) => m.LinkedInCallback));
export const ClaimPage = lazyPage(() => import('./claim_page').then((m) => m.ClaimPage));
export const MainPage = lazyPage(() => import('./main_page').then((m) => m.MainPage));
export const AmendatorPage = lazyPage(() => import('./amendator_page').then((m) => m.AmendatorPage));
export const ProfilePage = lazyPage(() => import('./profile_page').then((m) => m.ProfilePage));
export const MyEUBubblePage = lazyPage(() => import('./my_eu_bubble_page').then((m) => m.MyEUBubblePage));
export const AdminPanelPage = lazyPage(() => import('./admin_panel_page').then((m) => m.AdminPanelPage));
export const EUComplyPage = lazyPage(() => import('./eu_comply_page').then((m) => m.EUComplyPage));
export const TenderatorPage = lazyPage(() => import('./tenderator_page').then((m) => m.TenderatorPage));
export const AboutPage = lazyPage(() => import('./about_page').then((m) => m.AboutPage));
export const ApiPage = lazyPage(() => import('./api_page').then((m) => m.ApiPage));
export const ApiConsolePage = lazyPage(() => import('./api_console_page').then((m) => m.ApiConsolePage));
export const ApiBillingPage = lazyPage(() => import('./api_billing_page').then((m) => m.ApiBillingPage));
export const McpPage = lazyPage(() => import('./mcp_page').then((m) => m.McpPage));
export const ContactPage = lazyPage(() => import('./contact_page').then((m) => m.ContactPage));
export const PrivacyPage = lazyPage(() => import('./privacy_page').then((m) => m.PrivacyPage));
export const TermsPage = lazyPage(() => import('./terms_page').then((m) => m.TermsPage));
export const CookiesPage = lazyPage(() => import('./cookies_page').then((m) => m.CookiesPage));
export const SubprocessorsPage = lazyPage(() => import('./subprocessors_page').then((m) => m.SubprocessorsPage));

const BY_PATH: Record<string, { preload: () => Promise<unknown> }> = {
  '/login': LoginPage,
  '/signup': SignupPage,
  '/forgot-password': ForgotPasswordPage,
  '/reset-password': ResetPasswordPage,
  '/auth/linkedin/callback': LinkedInCallback,
  '/claim': ClaimPage,
  '/chat': MainPage,
  '/main': MainPage,
  '/amendator': AmendatorPage,
  '/profile': ProfilePage,
  '/my-eu-bubble': MyEUBubblePage,
  '/comparator': MyEUBubblePage,
  '/admin': AdminPanelPage,
  '/eulawcomply': EUComplyPage,
  '/tenderator': TenderatorPage,
  '/about': AboutPage,
  '/api': ApiPage,
  '/api/try': ApiConsolePage,
  '/api/console': ApiConsolePage,
  '/billing': ApiBillingPage,
  '/mcp': McpPage,
  '/contact': ContactPage,
  '/privacy': PrivacyPage,
  '/terms': TermsPage,
  '/cookies': CookiesPage,
  '/subprocessors': SubprocessorsPage,
  '/': LandingPage,
};

/** Fetches the page of an address before React starts. An unknown address needs nothing: it is sent home. */
export const preloadPage = (pathname: string): Promise<unknown> => {
  const path = pathname.replace(/\/+$/, '') || '/';
  return (BY_PATH[path] ?? BY_PATH[path.replace(/^(\/claim)\/.*/, '$1')] ?? LandingPage).preload();
};

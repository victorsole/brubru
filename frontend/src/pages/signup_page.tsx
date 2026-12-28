import { useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { GoogleLogin } from '@react-oauth/google';
import axios from 'axios';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../hooks/use_auth';
import { trackPreUserEvent } from '../services/preuser_tracker';
import './auth_pages.css';

const API_BASE_URL = import.meta.env?.VITE_API_URL || 'http://localhost:8000';

export const SignupPage = () => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { signup, loginWithGoogle, loginWithLinkedIn } = useAuth();

  const preselectedTier = searchParams.get('tier') || 'white';

  const [formData, setFormData] = useState({
    email: '',
    password: '',
    confirmPassword: '',
    full_name: '',
    organization: ''
  });
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setFormData({
      ...formData,
      [e.target.name]: e.target.value
    });
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');

    // Validate passwords match
    if (formData.password !== formData.confirmPassword) {
      setError(t('auth.errors.passwordsDoNotMatch'));
      return;
    }

    // Validate password strength
    if (formData.password.length < 8) {
      setError(t('auth.errors.passwordTooShort'));
      return;
    }

    if (!/\d/.test(formData.password)) {
      setError(t('auth.errors.passwordNeedsDigit'));
      return;
    }

    if (!/[A-Z]/.test(formData.password)) {
      setError(t('auth.errors.passwordNeedsUppercase'));
      return;
    }

    setLoading(true);

    try {
      await signup({
        email: formData.email,
        password: formData.password,
        full_name: formData.full_name,
        organization: formData.organization
      });

      // Track signup event before clearing pre-user data
      const preUserId = localStorage.getItem('brubru_preuser_id');
      if (preUserId) {
        trackPreUserEvent(preUserId, 'signed_up');
        try {
          await axios.post(`${API_BASE_URL}/api/auth/link-preuser`, { pre_user_id: preUserId });
        } catch { /* non-critical */ }
        localStorage.removeItem('brubru_preuser_id');
        localStorage.removeItem('brubru_preuser_queries');
      }

      // Redirect based on tier
      if (preselectedTier === 'yellow') {
        navigate('/checkout?tier=yellow');
      } else {
        navigate('/my-eu-bubble');
      }
    } catch (err: any) {
      setError(err.response?.data?.detail || t('auth.errors.signupFailed'));
    } finally {
      setLoading(false);
    }
  };

  const handleGoogleSuccess = async (credentialResponse: any) => {
    setLoading(true);
    setError('');
    try {
      await loginWithGoogle(credentialResponse);

      // Track signup event before clearing pre-user data
      const preUserIdGoogle = localStorage.getItem('brubru_preuser_id');
      if (preUserIdGoogle) {
        trackPreUserEvent(preUserIdGoogle, 'signed_up');
        try {
          await axios.post(`${API_BASE_URL}/api/auth/link-preuser`, { pre_user_id: preUserIdGoogle });
        } catch { /* non-critical */ }
        localStorage.removeItem('brubru_preuser_id');
        localStorage.removeItem('brubru_preuser_queries');
      }

      if (preselectedTier === 'yellow') {
        navigate('/checkout?tier=yellow');
      } else {
        navigate('/my-eu-bubble');
      }
    } catch (err: any) {
      setError(t('auth.errors.googleSignupFailed'));
    } finally {
      setLoading(false);
    }
  };

  const handleGoogleError = () => {
    setError(t('auth.errors.googleSignupFailed'));
  };

  const handleLinkedInLogin = () => {
    loginWithLinkedIn();
  };

  return (
    <div className="auth-page">
      <video
        className="auth-page__video"
        autoPlay
        loop
        muted
        playsInline
      >
        <source src="/assets/eu_flag.mp4" type="video/mp4" />
      </video>
      <div className="auth-page__overlay"></div>
      <div className="auth-page__container">
        <div className="auth-page__header">
          <img src="/assets/brubru_mainlogo.webp" alt="Brubru" className="auth-page__logo" />
          <h1>{t('auth.createYourAccount')}</h1>
          <p>
            {preselectedTier === 'yellow'
              ? t('auth.signupTrialSubtitle')
              : t('auth.signupSubtitle')}
          </p>
        </div>

        {error && (
          <div className="auth-page__error">
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="auth-page__form">
          <div className="auth-page__field">
            <label htmlFor="email">{t('auth.emailRequired')}</label>
            <input
              id="email"
              name="email"
              type="email"
              value={formData.email}
              onChange={handleChange}
              required
              autoComplete="email"
              disabled={loading}
            />
          </div>

          <div className="auth-page__field">
            <label htmlFor="full_name">{t('auth.fullName')}</label>
            <input
              id="full_name"
              name="full_name"
              type="text"
              value={formData.full_name}
              onChange={handleChange}
              autoComplete="name"
              disabled={loading}
            />
          </div>

          <div className="auth-page__field">
            <label htmlFor="organization">{t('auth.organisation')}</label>
            <input
              id="organization"
              name="organization"
              type="text"
              value={formData.organization}
              onChange={handleChange}
              autoComplete="organization"
              disabled={loading}
            />
          </div>

          <div className="auth-page__field">
            <label htmlFor="password">{t('auth.passwordRequired')}</label>
            <input
              id="password"
              name="password"
              type="password"
              value={formData.password}
              onChange={handleChange}
              required
              autoComplete="new-password"
              disabled={loading}
            />
            <small>{t('auth.passwordHint')}</small>
          </div>

          <div className="auth-page__field">
            <label htmlFor="confirmPassword">{t('auth.confirmPasswordRequired')}</label>
            <input
              id="confirmPassword"
              name="confirmPassword"
              type="password"
              value={formData.confirmPassword}
              onChange={handleChange}
              required
              autoComplete="new-password"
              disabled={loading}
            />
          </div>

          <button
            type="submit"
            className="btn btn--primary btn--full"
            disabled={loading}
          >
            {loading ? t('auth.creatingAccount') : t('auth.createAccount')}
          </button>
        </form>

        <div className="auth-page__divider">
          <span>{t('auth.signUpWith')}</span>
        </div>

        <div className="auth-page__oauth">
          <div className="google-login-wrapper">
            <GoogleLogin
              onSuccess={handleGoogleSuccess}
              onError={handleGoogleError}
              size="large"
              text="signup_with"
            />
            <button className="btn--oauth-google-custom">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
                <path d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z" fill="#4285F4"/>
                <path d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" fill="#34A853"/>
                <path d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" fill="#FBBC05"/>
                <path d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" fill="#EA4335"/>
              </svg>
              {t('auth.signUpWithGoogle')}
            </button>
          </div>
          <button
            onClick={handleLinkedInLogin}
            className="btn btn--oauth btn--oauth-linkedin"
            disabled={loading}
          >
            <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor">
              <path d="M20.447 20.452h-3.554v-5.569c0-1.328-.027-3.037-1.852-3.037-1.853 0-2.136 1.445-2.136 2.939v5.667H9.351V9h3.414v1.561h.046c.477-.9 1.637-1.85 3.37-1.85 3.601 0 4.267 2.37 4.267 5.455v6.286zM5.337 7.433c-1.144 0-2.063-.926-2.063-2.065 0-1.138.92-2.063 2.063-2.063 1.14 0 2.064.925 2.064 2.063 0 1.139-.925 2.065-2.064 2.065zm1.782 13.019H3.555V9h3.564v11.452zM22.225 0H1.771C.792 0 0 .774 0 1.729v20.542C0 23.227.792 24 1.771 24h20.451C23.2 24 24 23.227 24 22.271V1.729C24 .774 23.2 0 22.222 0h.003z"/>
            </svg>
            {t('auth.signUpWithLinkedIn')}
          </button>
        </div>

        <div className="auth-page__footer">
          <p>
            {t('auth.haveAccount')} <Link to="/login">{t('auth.logInLink')}</Link>
          </p>
          <p className="auth-page__terms">
            {t('auth.termsAgreement')}{' '}
            <a href="/terms" target="_blank">{t('auth.termsOfService')}</a> {t('auth.termsAnd')}{' '}
            <a href="/privacy" target="_blank">{t('auth.privacyPolicy')}</a>
          </p>
        </div>
      </div>
    </div>
  );
};

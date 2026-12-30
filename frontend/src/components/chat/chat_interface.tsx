// frontend/src/components/chat/chat_interface.tsx
import { useState, useRef, useEffect, useMemo } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import { MessageList } from './message_list';
import { DailyBrief } from './daily_brief';
import { OnboardingTour } from './onboarding_tour';
import { EmailCapture } from './email_capture';
import { InlineDocumentInvite } from './inline_document_invite';
import { PreUserPeek } from './preuser_peek';
import { BrubruIcon } from '../../icons/brubru_icon';
import { useAuth } from '../../hooks/use_auth';
import { useProactive } from '../../hooks/use_proactive';
import { useLegislativeTrains } from '../../hooks/use_legislative_trains';
import { trackPreUserEvent, getAbVariant } from '../../services/preuser_tracker';
import './chat_interface.css';

export interface Citation {
  id: number;
  type: string;
  title: string;
  url: string;
  metadata?: Record<string, any>;
}

export interface ChatAction {
  action_type: 'track_file' | 'generate_document' | 'open_amendator' | 'view_prediction' | 'view_calendar' | 'open_tenderator';
  label: string;
  icon: string;
  colour: string;
  route?: string;
  params: Record<string, any>;
  requires_auth: boolean;
  pre_user_label?: string;
}

export interface DraftedDocument {
  document_id?: string;
  document_subtype: string;
  title: string;
  preview: string;
  word_count: number;
  edit_url: string;
}

export interface Message {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: Date;
  citations?: Citation[];
  tokensUsed?: number;
  searchTimeMs?: number;
  contextsUsed?: number;
  actions?: ChatAction[];
  isStreaming?: boolean;
  draftedDocument?: DraftedDocument;
}

interface ChatInterfaceProps {
  initialQuestion?: string;
  documentIds?: string[];
  activeChatId?: string | null;
  onConversationUpdate?: () => void;
  /** Fired when the inline empty-state uploader completes an upload. */
  onDocumentUpload?: (documentId: string, file: File) => void;
}

// Pre-user helpers
const PRE_USER_QUERY_LIMIT = 3;

/**
 * The trial wall shown once a signed-out visitor spends their free queries.
 *
 * Defined once. It was written out twice, in the streaming and non-streaming
 * send handlers, and both copies listed four products against the canonical
 * six: "Document Generator" is not one of them (Documents is a sub-tab of My
 * EU Bubble), while Tenderator and the API were missing entirely. Chat is the
 * first thing a visitor meets, so this list is the product tour for anyone who
 * never gets further.
 */
const buildTrialWallMessage = (limit: number): string =>
  `You have used your ${limit} free queries. Start a free trial to keep asking, and to open the rest of Brubru:\n\n`
  + '- **My EU Bubble**, your cockpit: track files, news, votes, calendar, committee work, predictions and stakeholder maps\n'
  + '- **Amendator**, to draft EU legislative amendments in proper EP format\n'
  + '- **EU Law Comply**, for compliance gap analysis against the acts that bind you\n'
  + '- **Tenderator**, for EU tenders and funding calls matched to what you do\n'
  + '- **API**, the same EU data behind everything above, straight into your own tools\n\n'
  + '[Start your 14-day free trial](/signup)';

// Two identical sends inside this window are treated as one double-fire, not
// as a user deliberately repeating themselves (audit defect D6, 28 Jul 2026).
const DUPLICATE_SEND_WINDOW_MS = 3000;

const getPreUserId = (): string => {
  let id = localStorage.getItem('brubru_preuser_id');
  if (!id) {
    id = crypto.randomUUID();
    localStorage.setItem('brubru_preuser_id', id);
  }
  return id;
};

const getPreUserQueryCount = (): number => {
  return parseInt(localStorage.getItem('brubru_preuser_queries') || '0', 10);
};

const incrementPreUserQueryCount = (): number => {
  const count = getPreUserQueryCount() + 1;
  localStorage.setItem('brubru_preuser_queries', count.toString());
  return count;
};

const getProgressiveCTA = (queryNumber: number): string | null => {
  if (queryNumber <= 1) {
    // Query 1: No CTA - pure value delivery
    return null;
  }
  if (queryNumber === 2) {
    // Query 2: Subtle feature discovery
    return '\n\n---\n\nDid you know? Brubru can also track legislation, draft amendments, and generate position papers. [Discover all features](/signup)';
  }
  // Query 3: Prominent feature cards. Same canonical list as the trial wall;
  // this was the third hardcoded copy and also named a product that does not
  // exist ("Document Generator") while omitting Tenderator and the API.
  return '\n\n---\n\n**The rest of Brubru:**\n\n'
    + '- **My EU Bubble**, your cockpit: track files, news, votes, calendar, committee work, predictions and stakeholder maps\n'
    + '- **Amendator**, to draft EU legislative amendments in proper EP format\n'
    + '- **EU Law Comply**, for compliance gap analysis against the acts that bind you\n'
    + '- **Tenderator**, for EU tenders and funding calls matched to what you do\n'
    + '- **API**, the same EU data behind everything above, straight into your own tools\n\n'
    + '[Start your 14-day free trial](/signup)';
};

export interface DetectedEntities {
  mep_names: string[];
  committee_codes: string[];
  procedure_references: string[];
  celex_numbers: string[];
  policy_areas: string[];
}

export const ChatInterface = ({ initialQuestion, documentIds = [], activeChatId, onConversationUpdate, onDocumentUpload }: ChatInterfaceProps = {}) => {
  const { t, i18n } = useTranslation();
  const [messages, setMessages] = useState<Message[]>([]);
  // Read ?q= param directly from URL as well as initialQuestion prop
  const urlQuery = typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('q') : null;
  const urlAutofire = typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('autofire') : null;
  // `?context=policy_interests` (from the Policy Interests "Talk to Brubru" button)
  // routes this session to the lightweight taxonomy-mapping flow + chip suggestions.
  const urlNavContext = typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('context') : null;
  const [inputValue, setInputValue] = useState(initialQuestion || urlQuery || '');
  const autofirePendingRef = useRef<boolean>(urlAutofire === '1' && !!(initialQuestion || urlQuery));
  const [isLoading, setIsLoading] = useState(false);
  const [isStreaming, setIsStreaming] = useState(false);
  const [thinkingStatus, setThinkingStatus] = useState<string | null>(null);
  const [chatId, setChatId] = useState<string | null>(null);
  const [useContext] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [personalizedGreeting, setPersonalizedGreeting] = useState<string | null>(null);
  const [policyHooks, setPolicyHooks] = useState<Array<{ label: string; spoken: string; suggested_query: string; source: string }>>([]);
  const [detectedEntities, setDetectedEntities] = useState<DetectedEntities | null>(null);
  const [preUserQueryCount, setPreUserQueryCount] = useState<number>(getPreUserQueryCount());
  const abortControllerRef = useRef<AbortController | null>(null);

  const { isAuthenticated, user, token, updateProfile } = useAuth();
  // The signed-in empty state also shows the ProactiveOpener above Chat, built from
  // /api/proactive/pending. The greeting's hooks often carry the same briefings
  // (pick up where you left off, the morning brief), so drop any hook the opener
  // already raised, dismissed ones included, rather than show it twice (B244).
  const proactiveBriefings = useProactive((state) => state.briefings);
  const shownHooks = useMemo(() => {
    if (!isAuthenticated || proactiveBriefings.length === 0) return policyHooks;
    const norm = (v: string | null | undefined) => (v || '').replace(/\s+/g, ' ').trim().toLowerCase();
    const raised = new Set<string>();
    proactiveBriefings.forEach((b) => {
      [b.suggested_query, b.summary, b.title].forEach((v) => { const n = norm(v); if (n) raised.add(n); });
    });
    return policyHooks.filter((h) => !raised.has(norm(h.suggested_query)) && !raised.has(norm(h.spoken)));
  }, [policyHooks, proactiveBriefings, isAuthenticated]);
  const navigate = useNavigate();

  // API base URL - configure this in your environment
  const API_BASE_URL = import.meta.env?.VITE_API_URL || (window as any).REACT_APP_API_URL || 'http://localhost:8000';

  // --- Policy-interest navigation: "+ Add to my interests" chips ---------
  // When entered from the Policy Interests tab (?context=policy_interests),
  // we fetch the canonical taxonomy, detect which leaf names the assistant
  // proposed, and offer one-click chips that write them to the profile.
  const isPolicyNav = urlNavContext === 'policy_interests';
  const [piTaxoNames, setPiTaxoNames] = useState<string[]>([]);
  const [piAdded, setPiAdded] = useState<string[]>([]);

  useEffect(() => {
    if (!isPolicyNav) return;
    fetch(`${API_BASE_URL}/api/policy-taxonomy`)
      .then((r) => r.json())
      .then((d) => {
        if (Array.isArray(d?.categories)) {
          setPiTaxoNames(d.categories.flatMap((c: any) => (c.policy_areas || []).map((p: any) => p.name)));
        }
      })
      .catch(() => { /* chips simply won't render */ });
  }, [isPolicyNav, API_BASE_URL]);

  const parseInterests = (v: any): string[] => {
    try {
      const a = typeof v === 'string' ? JSON.parse(v) : v;
      return Array.isArray(a) ? a : [];
    } catch {
      return [];
    }
  };

  // Canonical leaves the assistant named in its latest reply, minus ones the
  // user already follows or just added (exact whole-name, case-insensitive).
  const piSuggestions = useMemo(() => {
    if (!isPolicyNav || piTaxoNames.length === 0) return [] as string[];
    const lastAssistant = [...messages].reverse().find((m) => m.role === 'assistant');
    if (!lastAssistant) return [] as string[];
    const haystack = lastAssistant.content.toLowerCase();
    const current = parseInterests(user?.policy_interests);
    return piTaxoNames.filter(
      (n) => haystack.includes(n.toLowerCase()) && !current.includes(n) && !piAdded.includes(n),
    );
  }, [isPolicyNav, piTaxoNames, messages, piAdded, user]);

  const addInterest = async (name: string) => {
    const current = parseInterests(user?.policy_interests);
    if (!current.includes(name)) {
      try {
        await updateProfile({ policy_interests: JSON.stringify([...current, name]) });
      } catch {
        return; // leave the chip in place so the user can retry
      }
    }
    setPiAdded((prev) => (prev.includes(name) ? prev : [...prev, name]));
  };

  // Admin-managed example prompts
  interface ExamplePrompt { id: string; text: string }
  const [examplePrompts, setExamplePrompts] = useState<ExamplePrompt[] | null>(null);

  // Fetch personalized greeting on mount (available to all tiers).
  // Pre-users go through the public endpoint, which still returns hooks
  // sourced from the daily brief so the empty state is never silent.
  useEffect(() => {
    const fetchGreeting = async () => {
      try {
        if (!isAuthenticated) {
          const preUserId = getPreUserId();
          trackPreUserEvent(preUserId, 'page_load');
          const response = await axios.get(`${API_BASE_URL}/api/personalization/greeting/public`, {
            params: { pre_user_id: preUserId },
          });
          setPersonalizedGreeting(response.data?.message || null);
          setPolicyHooks(response.data?.policy_hooks || []);
          return;
        }

        if (!user) return;
        const previousLogin = sessionStorage.getItem('brubru_previous_login');
        const params: Record<string, string> = {};
        if (previousLogin) params.previous_last_login = previousLogin;
        const response = await axios.get(`${API_BASE_URL}/api/personalization/greeting`, { params });
        setPersonalizedGreeting(response.data?.message || null);
        setPolicyHooks(response.data?.policy_hooks || []);
        sessionStorage.removeItem('brubru_previous_login');
      } catch (err) {
        console.error('Failed to fetch greeting:', err);
        // Silently fail. The empty state still renders via t('chat.welcome').
      }
    };

    fetchGreeting();
  }, [isAuthenticated, user, API_BASE_URL]);

  // Load example prompts for the empty state (fallback to i18n on failure)
  useEffect(() => {
    const fetchExamples = async () => {
      try {
        // Use the in-app language choice, not the browser locale: a user who
        // switched Brubru to Catalan gets Catalan example prompts.
        const locale = (i18n.language || navigator.language || 'en').toLowerCase();
        const tier = (user?.subscription_tier || 'blue').toLowerCase();
        const resp = await axios.get(`${API_BASE_URL}/api/chat/examples`, {
          params: { locale, scope: 'main_chat', tier, limit: 4 },
        });
        const items = Array.isArray(resp.data) ? resp.data as ExamplePrompt[] : [];
        if (items.length > 0) setExamplePrompts(items);
        else setExamplePrompts([]);
      } catch (e) {
        setExamplePrompts([]);
      }
    };
    fetchExamples();
  }, [API_BASE_URL, user?.subscription_tier]);

  // Cycle generic status messages during non-streaming (isLoading) requests
  useEffect(() => {
    if (!isLoading) {
      setThinkingStatus(null);
      return;
    }
    const messages = [
      'Searching EU legislation...',
      'Consulting knowledge base...',
      'Composing response...',
    ];
    let index = 0;
    setThinkingStatus(messages[0]);
    const interval = setInterval(() => {
      index = (index + 1) % messages.length;
      setThinkingStatus(messages[index]);
    }, 1500);
    return () => clearInterval(interval);
  }, [isLoading]);

  // Handle initial question from EU Law Comply, daily brief ?q= param, or other sources
  const initialQuestionConsumed = useRef(false);
  useEffect(() => {
    if (initialQuestion && !initialQuestionConsumed.current) {
      setInputValue(initialQuestion);
      initialQuestionConsumed.current = true;
    }
  }, [initialQuestion]);

  // Auto-fire the chat when /chat?q=...&autofire=1 (used by the Dashboard
  // tile + ProactiveOpener "Tell me more" CTA). We call the send function
  // directly with the explicit text so we don't depend on the state-closure
  // having flushed. The ref + sessionStorage key together dedupe across
  // React StrictMode's double-invocation in dev.
  // Guards against the same message being sent twice before React state has
  // re-rendered (audit defect D6, 28 Jul 2026). Every send path funnels through
  // handleSendMessageStreaming, so one ref covers the Send button, the Enter
  // key, the autofire effect, the Dashboard tile and the briefing cards alike.
  const inFlightSendRef = useRef<{ text: string; at: number }>({ text: '', at: 0 });

  const autofireFiredRef = useRef(false);
  useEffect(() => {
    if (!autofirePendingRef.current || autofireFiredRef.current) return;
    const text = (initialQuestion || urlQuery || '').trim();
    if (!text) return;
    if (isLoading || isStreaming) return;
    const dedupeKey = `brubru_autofire:${text}`;
    if (typeof sessionStorage !== 'undefined' && sessionStorage.getItem(dedupeKey) === '1') {
      autofireFiredRef.current = true;
      autofirePendingRef.current = false;
      return;
    }
    autofireFiredRef.current = true;
    autofirePendingRef.current = false;
    try {
      sessionStorage.setItem(dedupeKey, '1');
      // Clear after a short window so the same prompt can fire again on a
      // later visit if the user genuinely re-triggers it.
      setTimeout(() => sessionStorage.removeItem(dedupeKey), 4000);
    } catch {
      /* ignore sessionStorage failures (e.g. private mode) */
    }
    void handleSendMessageStreaming(text);
  }, [initialQuestion, urlQuery, isLoading, isStreaming]);

  // Load messages when activeChatId changes (clicking a previous conversation)
  useEffect(() => {
    if (activeChatId === undefined) return; // prop not provided

    if (activeChatId === null) {
      // New chat requested -- but preserve initialQuestion or ?q= param if present
      setMessages([]);
      setChatId(null);
      if (!initialQuestion && !urlQuery) {
        setInputValue('');
      }
      setError(null);
      return;
    }

    const loadConversation = async () => {
      try {
        // Auth: JWT for signed-in users, pre_user_id for anonymous sessions.
        // Backend enforces ownership and returns 404 on any mismatch.
        const historyUrl = isAuthenticated
          ? `${API_BASE_URL}/api/chat/history/${activeChatId}`
          : `${API_BASE_URL}/api/chat/history/${activeChatId}?pre_user_id=${encodeURIComponent(getPreUserId())}`;
        const response = await fetch(historyUrl, {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
        });
        if (!response.ok) throw new Error('Failed to load conversation');
        const data = await response.json();

        const loaded: Message[] = (data.messages || []).map((m: any) => ({
          id: m.id || crypto.randomUUID(),
          role: m.role,
          content: m.content,
          timestamp: new Date(m.timestamp),
          citations: m.citations || [],
        }));

        setMessages(loaded);
        setChatId(activeChatId);
        setInputValue('');
        setError(null);
      } catch (err) {
        console.error('Failed to load conversation:', err);
        setError('Failed to load conversation');
      }
    };

    loadConversation();
  }, [activeChatId, API_BASE_URL]);

  const handleSendMessage = async () => {
    if (!inputValue.trim() || isLoading) return;

    const userMessage: Message = {
      id: Date.now().toString(),
      role: 'user',
      content: inputValue,
      timestamp: new Date(),
    };

    // Pre-user query limit check
    if (!isAuthenticated) {
      const count = getPreUserQueryCount();
      if (count >= PRE_USER_QUERY_LIMIT) {
        const blockedMessage: Message = {
          id: 'blocked_' + Date.now(),
          role: 'assistant',
          content: buildTrialWallMessage(PRE_USER_QUERY_LIMIT),
          timestamp: new Date(),
        };
        setMessages((prev) => [...prev, userMessage, blockedMessage]);
        setInputValue('');
        return;
      }
    }

    setMessages((prev) => [...prev, userMessage]);
    const currentInput = inputValue;
    setInputValue('');
    setIsLoading(true);
    setError(null);

    try {
      // Create abort controller for cancellation
      abortControllerRef.current = new AbortController();

      const response = await fetch(`${API_BASE_URL}/api/chat/message`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          message: currentInput,
          chat_id: chatId,
          // user_id is now derived from the JWT by the backend; this body
          // field is retained for back-compat but is ignored server-side.
          user_id: user?.id || null,
          pre_user_id: !isAuthenticated ? getPreUserId() : null,
          document_ids: documentIds.length > 0 ? documentIds : null,
          use_context: useContext,
          stream: false,
        }),
        signal: abortControllerRef.current.signal,
      });

      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
      }

      const data = await response.json();

      // Store chat_id for conversation continuity
      if (data.chat_id && !chatId) {
        setChatId(data.chat_id);
      }

      // For pre-users, increment count, track event, and append progressive CTA
      let messageContent = data.message;
      if (!isAuthenticated) {
        const newCount = incrementPreUserQueryCount();
        setPreUserQueryCount(newCount);
        const eventType = newCount <= 3 ? `query_${newCount}` : 'query_3';
        trackPreUserEvent(getPreUserId(), eventType);
        const cta = getProgressiveCTA(newCount);
        if (cta) {
          messageContent += cta;
        }
      }

      const aiMessage: Message = {
        id: data.chat_id + '_' + Date.now(),
        role: 'assistant',
        content: messageContent,
        timestamp: new Date(data.timestamp),
        citations: data.citations || [],
        tokensUsed: data.tokens_used,
        searchTimeMs: data.search_time_ms,
        contextsUsed: data.citations?.length || 0,
        actions: data.actions || [],
      };

      setMessages((prev) => [...prev, aiMessage]);
      onConversationUpdate?.();
    } catch (err: any) {
      if (err.name === 'AbortError') {
        console.log('Request aborted');
        return;
      }

      console.error('Failed to send message:', err);
      setError(t('chat.failedResponse'));

      // Add error message to chat
      const errorMessage: Message = {
        id: 'error_' + Date.now(),
        role: 'assistant',
        content: t('chat.errorMessage'),
        timestamp: new Date(),
      };
      setMessages((prev) => [...prev, errorMessage]);
    } finally {
      setIsLoading(false);
      abortControllerRef.current = null;
    }
  };

  const handleSendMessageStreaming = async (overrideText?: string) => {
    // Allow callers (e.g. the autofire effect) to bypass the inputValue
    // closure when they already know the text. Falls back to the state
    // when called from the Send button or Enter-key handler.
    const messageText = (overrideText !== undefined ? overrideText : inputValue);
    if (!messageText.trim() || isLoading || isStreaming) return;

    // isLoading / isStreaming are React state, so two calls landing before the
    // first re-render both read `false` and both open a conversation. On
    // 24 Jul 2026 a subscriber's briefing-card query was sent twice, 708 ms
    // apart, creating two chats and billing two model calls (audit defect D6).
    // A ref is synchronous, so it closes the window that state cannot.
    const now = Date.now();
    const trimmed = messageText.trim();
    if (
      inFlightSendRef.current.text === trimmed
      && now - inFlightSendRef.current.at < DUPLICATE_SEND_WINDOW_MS
    ) {
      return;
    }
    inFlightSendRef.current = { text: trimmed, at: now };

    const userMessage: Message = {
      id: Date.now().toString(),
      role: 'user',
      content: messageText,
      timestamp: new Date(),
    };

    // Pre-user query limit check
    if (!isAuthenticated) {
      const count = getPreUserQueryCount();
      if (count >= PRE_USER_QUERY_LIMIT) {
        const blockedMessage: Message = {
          id: 'blocked_' + Date.now(),
          role: 'assistant',
          content: buildTrialWallMessage(PRE_USER_QUERY_LIMIT),
          timestamp: new Date(),
        };
        setMessages((prev) => [...prev, userMessage, blockedMessage]);
        setInputValue('');
        return;
      }
    }

    setMessages((prev) => [...prev, userMessage]);
    const currentInput = messageText;
    setInputValue('');
    setIsStreaming(true);
    setError(null);

    // Streaming message placeholder -- added to messages only when first text arrives
    const streamingMessageId = 'streaming_' + Date.now();
    let messageAdded = false;

    try {
      abortControllerRef.current = new AbortController();

      const response = await fetch(`${API_BASE_URL}/api/chat/stream`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          message: currentInput,
          chat_id: chatId,
          // user_id is now derived from the JWT by the backend; this body
          // field is retained for back-compat but is ignored server-side.
          user_id: user?.id || null,
          pre_user_id: !isAuthenticated ? getPreUserId() : null,
          document_ids: documentIds.length > 0 ? documentIds : null,
          use_context: useContext,
          nav_context: urlNavContext || null,
        }),
        signal: abortControllerRef.current.signal,
      });

      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
      }

      const reader = response.body?.getReader();
      const decoder = new TextDecoder();

      if (!reader) {
        throw new Error('No response body');
      }

      let accumulatedContent = '';
      let sseBuffer = '';  // Buffer for incomplete SSE lines across reads

      while (true) {
        const { done, value } = await reader.read();

        if (done) break;

        // Append new data to buffer, then split on double-newline (SSE event boundary)
        sseBuffer += decoder.decode(value, { stream: true });
        const parts = sseBuffer.split('\n');

        // Keep the last part in the buffer (it may be incomplete)
        sseBuffer = parts.pop() || '';

        for (const line of parts) {
          if (line.startsWith('data: ')) {
            const content = line.slice(6);

            if (content === '[DONE]') {
              setThinkingStatus(null);
              break;
            }

            // Parse status/entity events from backend
            if (content.startsWith('{')) {
              try {
                const parsed = JSON.parse(content);
                // First event of the stream: the conversation id. Until 5 Aug
                // 2026 the streaming path sent chat_id up but never read one
                // back, so chatId stayed null and every message started a
                // fresh conversation -- Chat could not remember the previous
                // turn. Functional update: the chatId captured in this
                // closure is stale by the time the event arrives.
                if (parsed.type === 'chat' && typeof parsed.chat_id === 'string') {
                  setChatId((prev) => prev ?? parsed.chat_id);
                  continue;
                }
                if (parsed.type === 'status') {
                  setThinkingStatus(parsed.message);
                  continue;
                }
                if (parsed.type === 'entities') {
                  setDetectedEntities({
                    mep_names: parsed.mep_names || [],
                    committee_codes: parsed.committee_codes || [],
                    procedure_references: parsed.procedure_references || [],
                    celex_numbers: parsed.celex_numbers || [],
                    policy_areas: parsed.policy_areas || [],
                  });
                  continue;
                }
                // Backend finished post-processing the completed response
                // (orphan [N] citation stripping, fabricated-link removal,
                // URL hyphen normalisation, legislation linkification). The
                // raw tokens are already on screen, so swap in the cleaned
                // text. Only sent when clean-up actually changed something.
                if (parsed.type === 'replace' && typeof parsed.content === 'string') {
                  accumulatedContent = parsed.content;
                  setMessages((prev) =>
                    prev.map((msg) =>
                      msg.id === streamingMessageId
                        ? { ...msg, content: accumulatedContent }
                        : msg
                    )
                  );
                  continue;
                }
                // The sources behind the [N] markers. Until 28 July 2026 the
                // streaming path never sent these, so every streamed answer
                // rendered bare markers with no reference list underneath.
                if (parsed.type === 'citations' && Array.isArray(parsed.citations)) {
                  const withIds: Citation[] = parsed.citations.map(
                    (c: Partial<Citation>, i: number) => ({
                      id: typeof c.id === 'number' ? c.id : i + 1,
                      type: c.type || 'source',
                      title: c.title || 'Source',
                      url: c.url || '',
                      metadata: c.metadata,
                    })
                  );
                  setMessages((prev) =>
                    prev.map((msg) =>
                      msg.id === streamingMessageId
                        // contextsUsed drives the "Used N EU documents" line.
                        // Only the non-streaming handler ever set it, and the
                        // UI never calls that one, so the sources panel was
                        // unreachable on every real answer.
                        ? { ...msg, citations: withIds, contextsUsed: withIds.length }
                        : msg
                    )
                  );
                  continue;
                }
                if (parsed.type === 'actions' && parsed.actions) {
                  setMessages((prev) =>
                    prev.map((msg) =>
                      msg.id === streamingMessageId
                        ? { ...msg, actions: parsed.actions }
                        : msg
                    )
                  );
                  continue;
                }
                // Any other control event is a newer backend talking to an
                // older bundle. Swallow it. Falling through would append the
                // raw JSON to the answer as visible text, which is how every
                // past event addition (citations, replace) could surface as
                // gibberish in a stale tab.
                if (parsed && typeof parsed.type === 'string') {
                  continue;
                }
              } catch {
                // Not JSON -- treat as text chunk
              }
            }

            // Decode escaped newlines from SSE transport
            const decoded = content.replace(/\\n/g, '\n');
            accumulatedContent += decoded;

            // First real text chunk: add message frame and clear status
            if (!messageAdded) {
              messageAdded = true;
              setThinkingStatus(null);
              setMessages((prev) => [...prev, {
                id: streamingMessageId,
                role: 'assistant' as const,
                content: accumulatedContent,
                timestamp: new Date(),
                citations: [],
                isStreaming: true,
              }]);
            } else {
              // Update streaming message with accumulated content
              setMessages((prev) =>
                prev.map((msg) =>
                  msg.id === streamingMessageId
                    ? { ...msg, content: accumulatedContent }
                    : msg
                )
              );
            }
          }
        }
      }
      // Mark streaming complete -- triggers full markdown render
      setMessages((prev) =>
        prev.map((msg) =>
          msg.id === streamingMessageId
            ? { ...msg, isStreaming: false }
            : msg
        )
      );

      // For pre-users, increment count, track event, and append progressive CTA after streaming
      if (!isAuthenticated) {
        const newCount = incrementPreUserQueryCount();
        setPreUserQueryCount(newCount);
        const eventType = newCount <= 3 ? `query_${newCount}` : 'query_3';
        trackPreUserEvent(getPreUserId(), eventType);
        const cta = getProgressiveCTA(newCount);
        if (cta) {
          setMessages((prev) =>
            prev.map((msg) =>
              msg.id === streamingMessageId
                ? { ...msg, content: msg.content + cta }
                : msg
            )
          );
        }
      }
      onConversationUpdate?.();
    } catch (err: any) {
      if (err.name === 'AbortError') {
        console.log('Streaming aborted');
        return;
      }

      console.error('Streaming failed, falling back to non-streaming:', err);

      // Fallback: remove the streaming message (if it was added) and retry via non-streaming
      if (messageAdded) {
        setMessages((prev) => prev.filter((msg) => msg.id !== streamingMessageId));
      }
      setIsStreaming(false);
      setThinkingStatus(null);
      abortControllerRef.current = null;

      // Restore input so handleSendMessage can use it
      setInputValue(currentInput);
      // Small delay to let state settle, then call non-streaming path
      setTimeout(() => {
        handleSendMessage();
      }, 100);
      return;
    } finally {
      setIsStreaming(false);
      setThinkingStatus(null);
      abortControllerRef.current = null;
    }
  };

  const cancelRequest = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
  };

  const handleKeyPress = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSendMessageStreaming();
    }
  };

  // Example click -> set input and focus (no auto-send)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const handleExampleClick = async (example: ExamplePrompt | string) => {
    const text = typeof example === 'string' ? example : example.text;
    setInputValue(text);
    if (typeof example !== 'string' && example.id) {
      try {
        await fetch(`${API_BASE_URL}/api/chat/examples/${example.id}/track`, { method: 'POST' });
      } catch {}
    }
    requestAnimationFrame(() => textareaRef.current?.focus());
  };

  const handleActionClick = (action: ChatAction) => {
    // Pre-user: send to the demo invitation on the landing page
    if (!isAuthenticated) {
      navigate('/#demo');
      return;
    }

    switch (action.action_type) {
      case 'track_file': {
        const ref = action.params.procedure_ref;
        if (ref) {
          useLegislativeTrains.getState().trackFile(ref);
        }
        break;
      }
      case 'generate_document':
        navigate('/chat', {
          state: {
            openDocGenerator: true,
            docType: action.params.document_type,
            topic: action.params.topic,
          },
        });
        break;
      case 'open_amendator':
      case 'view_prediction':
      case 'view_calendar':
      case 'open_tenderator':
        if (action.route) {
          navigate(action.route);
        }
        break;
    }
  };

  return (
    <div className="chat-interface">
      {/* Onboarding tour for pre-users */}
      <OnboardingTour isAuthenticated={isAuthenticated} />

      {/* Settings Bar - Commented out: EU Context is always enabled for Brubru */}
      {/* <div className="chat-interface__settings">
        <label className="chat-interface__setting">
          <input
            type="checkbox"
            checked={useContext}
            onChange={(e) => setUseContext(e.target.checked)}
          />
          <span>{t('chat.useEuContext')}</span>
        </label>
        {chatId && (
          <span className="chat-interface__chat-id">
            Chat ID: {chatId.slice(0, 8)}...
          </span>
        )}
      </div> */}

      {/* Error Banner */}
      {error && (
        <div className="chat-interface__error">
          <span>⚠️ {error}</span>
          <button onClick={() => setError(null)}>×</button>
        </div>
      )}

      {/* Messages */}
      <div className="chat-interface__messages">
        {messages.length === 0 ? (
          <div className="chat-interface__empty">
            <BrubruIcon size={3} color="var(--color-primary)" className="chat-interface__empty-icon" />
            <h2>{!isAuthenticated ? t('chat.preuser.headline') : (personalizedGreeting || t('chat.welcome'))}</h2>

            {!isAuthenticated && (
              <>
                <p className="chat-interface__lead-tagline">{t('chat.preuser.tagline')}</p>
                <PreUserPeek
                  onStartTrial={() => {
                    trackPreUserEvent(getPreUserId(), 'peek_cta_clicked');
                    navigate('/signup');
                  }}
                />
              </>
            )}

            {shownHooks.length > 0 && (
              <div className="chat-interface__hooks" role="group" aria-label={t('chat.brubruNoticed')}>
                <div className="chat-interface__hooks-lede">
                  <span className="mdi mdi-bell-ring-outline" aria-hidden="true" />
                  <span>{t('chat.brubruNoticed')}</span>
                </div>
                {shownHooks.map((hook, idx) => (
                  <button
                    key={`${hook.source}-${idx}`}
                    type="button"
                    className="chat-interface__hook"
                    onClick={() => {
                      if (!isAuthenticated) {
                        trackPreUserEvent(getPreUserId(), 'greeting_hook_clicked', { source: hook.source });
                      }
                      void handleSendMessageStreaming(hook.suggested_query);
                    }}
                    title={hook.suggested_query}
                  >
                    <span className="mdi mdi-message-text-outline chat-interface__hook-icon" aria-hidden="true" />
                    <span className="chat-interface__hook-body">
                      <span className="chat-interface__hook-spoken">{hook.spoken}</span>
                      <span className="chat-interface__hook-cta">{t('chat.tellMeMore')}</span>
                    </span>
                    <span className="mdi mdi-arrow-right chat-interface__hook-arrow" aria-hidden="true" />
                  </button>
                ))}
              </div>
            )}

            {/* Companion move: invite the user to drop a document Brubru can read. */}
            <InlineDocumentInvite onUpload={onDocumentUpload} />

            {/* Dashboard grid: headlines + example prompts + stats */}
            <DailyBrief
              onQueryClick={(query) => {
                setInputValue(query);
                requestAnimationFrame(() => textareaRef.current?.focus());
              }}
              examplePrompts={(() => {
                const base = examplePrompts && examplePrompts.length > 0 ? examplePrompts : [
                  { id: 'f1', text: t('chat.example1') },
                  { id: 'f2', text: t('chat.example2') },
                  { id: 'f3', text: t('chat.example3') },
                  { id: 'f4', text: t('chat.example4') },
                ];
                // Pre-users lead with the meta "what is Brubru" prompt (the (1) narration).
                return isAuthenticated ? base : [{ id: 'meta', text: t('chat.preuser.meta') }, ...base];
              })()}
              onExampleClick={handleExampleClick}
            />
          </div>
        ) : (
          <MessageList
            messages={messages}
            chatId={chatId}
            onFollowUpClick={(text) => {
              setInputValue(text);
              requestAnimationFrame(() => textareaRef.current?.focus());
            }}
            abVariant={!isAuthenticated ? getAbVariant(getPreUserId()) : undefined}
            detectedEntities={detectedEntities}
            preUserQueryCount={preUserQueryCount}
            onSmartSuggestionClick={(text) => {
              trackPreUserEvent(getPreUserId(), 'smart_suggestion_clicked', { suggestion: text });
              setInputValue(text);
              requestAnimationFrame(() => textareaRef.current?.focus());
            }}
            onActionClick={handleActionClick}
          />
        )}

        {/* Policy-interest chips: one-click "add to my interests" for the
            canonical areas Brubru proposed (only in the PI navigation flow). */}
        {isPolicyNav && (piSuggestions.length > 0 || piAdded.length > 0) && (
          <div className="chat-interface__pi-chips">
            {piSuggestions.length > 0 && (
              <>
                <span className="chat-interface__pi-chips-label">
                  {t('chat.addToInterests', 'Add to your policy interests:')}
                </span>
                {piSuggestions.map((name) => (
                  <button
                    key={name}
                    type="button"
                    className="chat-interface__pi-chip"
                    onClick={() => addInterest(name)}
                  >
                    + {name}
                  </button>
                ))}
              </>
            )}
            {piAdded.length > 0 && (
              <span className="chat-interface__pi-added">
                {t('chat.interestsAdded', 'Added:')} {piAdded.join(', ')} ·{' '}
                <button
                  type="button"
                  className="chat-interface__pi-open"
                  onClick={() => navigate('/my-eu-bubble?tab=policy_interests')}
                >
                  {t('chat.openPolicyInterests', 'Open Policy Interests')}
                </button>
              </span>
            )}
          </div>
        )}

        {/* Email capture prompt after first assistant response */}
        {!isAuthenticated && messages.filter(m => m.role === 'assistant').length === 1 && (
          <EmailCapture preUserId={getPreUserId()} />
        )}

        <AnimatePresence>
          {(isLoading || isStreaming) && (
            <motion.div
              key="typing"
              className="chat-interface__typing"
              initial={{ opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6 }}
              transition={{ duration: 0.16 }}
            >
              <img
                src="/assets/brubru_icon_colours.png"
                alt={t('chatInterface.brubruThinking')}
                className="chat-interface__typing-logo"
              />
              <span className="chat-interface__typing-text">
                {thinkingStatus ? (
                  thinkingStatus
                ) : isStreaming ? (
                  <>
                    Streaming<span className="chat-interface__cursor">|</span>
                  </>
                ) : (
                  'Thinking...'
                )}
              </span>
            </motion.div>
          )}
        </AnimatePresence>
      </div>

      {/* Input Container */}
      <div className="chat-interface__input-container">
        <textarea
          className="chat-interface__input"
          placeholder={isAuthenticated ? t('chat.placeholder') : t('chat.preuser.placeholder')}
          value={inputValue}
          onChange={(e) => setInputValue(e.target.value)}
          onKeyPress={handleKeyPress}
          rows={3}
          disabled={isLoading || isStreaming}
          ref={textareaRef}
          style={{
            color: '#111827',
            backgroundColor: '#ffffff',
            WebkitTextFillColor: '#111827',
            caretColor: '#111827'
          }}
        />
        <div className="chat-interface__input-actions">
          {(isLoading || isStreaming) ? (
            <button
              className="chat-interface__cancel-button button button-secondary"
              onClick={cancelRequest}
            >
              {t('chat.cancel')}
            </button>
          ) : (
            <button
              className="chat-interface__send-button button button-primary"
              onClick={() => handleSendMessageStreaming()}
              disabled={!inputValue.trim()}
              title={t('chat.sendMessage')}
            >
              {t('chat.send')}
            </button>
          )}
        </div>
      </div>
    </div>
  );
};

import { onBeforeUnmount, onMounted, readonly, ref, watch } from "vue";
import { isAxiosError } from "axios";
import { axiosInstance } from "../api/api";
import { postNABatTokenRefresh } from "../api/NABatApi";
import { NABAT_PATH_REGEX } from "../constants";
import { usePrompt } from "./prompt-service";
import { decodeJWT } from "./useJWTToken";

// Refresh this long before the access token expires (capped at half its lifetime, so a
// very short-lived token doesn't trigger a refresh as soon as it's issued).
const REFRESH_LEAD_SECONDS = 60;
// After a refresh fails for a transient reason (network, 5xx), try again after this long.
const REFRESH_RETRY_MS = 15_000;

// Force setting of the tokens to happen with the exported setters
const _nabatApiToken = ref("");
const _nabatRefreshToken = ref("");
// Set when NABat's Keycloak rejects the refresh token (e.g. the SSO session ended). The
// user has to re-open BatAI from NABat to get new tokens.
const _nabatSessionEnded = ref(false);

const nabatApiToken = readonly(_nabatApiToken);
const nabatRefreshToken = readonly(_nabatRefreshToken);
const nabatSessionEnded = readonly(_nabatSessionEnded);

// When the current access token was received, by the local clock. Timing the refresh
// from this plus the token's own lifetime (exp - iat) avoids relying on the browser's
// clock agreeing with Keycloak's.
let apiTokenReceivedAt = 0;
let inflightRefresh: Promise<void> | null = null;
let refreshTimer: ReturnType<typeof setTimeout> | null = null;
// Number of mounted pages that want the tokens kept fresh.
let autoRefreshUsers = 0;

axiosInstance.interceptors.request.use((config) => {
  if (NABAT_PATH_REGEX.test(config.url ?? "") && nabatApiToken.value) {
    config.headers.Authorization = `Bearer ${nabatApiToken.value}`;
  }
  return config;
});

function storeApiToken(token: string) {
  _nabatApiToken.value = token;
  apiTokenReceivedAt = Date.now();
  _nabatSessionEnded.value = false;
  scheduleRefresh();
}

function storeRefreshToken(token: string) {
  _nabatRefreshToken.value = token;
  _nabatSessionEnded.value = false;
  scheduleRefresh();
}

/**
 * Exchange the refresh token for new tokens. Concurrent callers share one request:
 * if Keycloak rotates refresh tokens, a second request with the old one would fail.
 */
function refreshTokens(): Promise<void> {
  if (!inflightRefresh) {
    inflightRefresh = (async () => {
      const data = await postNABatTokenRefresh(_nabatRefreshToken.value);
      // Store the refresh token first: storeApiToken reschedules using both.
      if (data.refresh_token) {
        _nabatRefreshToken.value = data.refresh_token;
      }
      storeApiToken(data.access_token);
    })().finally(() => {
      inflightRefresh = null;
    });
  }
  return inflightRefresh;
}

function clearRefreshTimer() {
  if (refreshTimer !== null) {
    clearTimeout(refreshTimer);
    refreshTimer = null;
  }
}

function msUntilRefreshDue(): number | null {
  const claims = decodeJWT(_nabatApiToken.value);
  if (typeof claims?.exp !== "number") {
    return null;
  }
  const lifetimeSeconds =
    typeof claims.iat === "number"
      ? claims.exp - claims.iat
      : // No iat: fall back to the local clock.
        claims.exp - apiTokenReceivedAt / 1000;
  const leadSeconds = Math.min(REFRESH_LEAD_SECONDS, lifetimeSeconds / 2);
  const elapsedMs = Date.now() - apiTokenReceivedAt;
  return Math.max(0, (lifetimeSeconds - leadSeconds) * 1000 - elapsedMs);
}

function scheduleRefresh() {
  clearRefreshTimer();
  if (
    autoRefreshUsers === 0 ||
    _nabatSessionEnded.value ||
    !_nabatRefreshToken.value
  ) {
    return;
  }
  // No usable access token yet (but a refresh token): get one now.
  const delayMs = _nabatApiToken.value ? msUntilRefreshDue() : 0;
  if (delayMs === null) {
    return;
  }
  refreshTimer = setTimeout(runScheduledRefresh, delayMs);
}

async function runScheduledRefresh() {
  refreshTimer = null;
  try {
    // On success, storeApiToken schedules the next refresh.
    await refreshTokens();
  } catch (error) {
    const status = isAxiosError(error) ? error.response?.status : undefined;
    if (status !== undefined && status >= 400 && status < 500) {
      // Keycloak rejected the refresh token, so retrying won't help.
      _nabatSessionEnded.value = true;
      return;
    }
    if (autoRefreshUsers > 0) {
      refreshTimer = setTimeout(runScheduledRefresh, REFRESH_RETRY_MS);
    }
  }
}

// Browsers throttle timers in background tabs, so a scheduled refresh can fire late.
// Re-check as soon as the tab is visible again; this refreshes immediately if overdue.
function onVisibilityChange() {
  if (document.visibilityState === "visible") {
    scheduleRefresh();
  }
}

function startAutoRefresh() {
  autoRefreshUsers += 1;
  if (autoRefreshUsers === 1) {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }
  scheduleRefresh();
}

function stopAutoRefresh() {
  autoRefreshUsers = Math.max(0, autoRefreshUsers - 1);
  if (autoRefreshUsers === 0) {
    document.removeEventListener("visibilitychange", onVisibilityChange);
    clearRefreshTimer();
  }
}

/**
 * Keep the NABat tokens fresh while the calling component is mounted, and tell the
 * user if they can no longer be refreshed. Must be called from a component's setup.
 */
export function useNABatTokenAutoRefresh() {
  const { prompt } = usePrompt();
  watch(
    nabatSessionEnded,
    async (ended) => {
      if (ended) {
        await prompt({
          title: "NABat Session Ended",
          text: [
            "Your NABat login has expired, so BatAI can no longer load or save NABat data.",
            "Re-open BatAI from NABat to continue.",
          ],
        });
      }
    },
    { immediate: true },
  );
  onMounted(startAutoRefresh);
  onBeforeUnmount(stopAutoRefresh);
}

export default function useNABatTokens() {
  return {
    setApiToken: storeApiToken,
    setRefreshToken: storeRefreshToken,
    nabatApiToken,
    nabatRefreshToken,
    nabatSessionEnded,
  };
}

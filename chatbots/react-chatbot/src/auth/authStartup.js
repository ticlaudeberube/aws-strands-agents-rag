// Decide how the app should start Cognito authentication without redirecting
// again while Amplify is processing an OAuth callback.

let redirectPromise;

/**
 * Whether a URL contains an OAuth authorization response from Cognito.
 * @param {string} [url]
 * @returns {boolean}
 */
export function isOAuthCallbackUrl(
  url = typeof window !== 'undefined' ? window.location.href : ''
) {
  if (!url) return false;

  try {
    const query = url.includes('?')
      ? url.slice(url.indexOf('?') + 1).split('#', 1)[0]
      : '';
    const params = new URLSearchParams(query);
    return params.has('code') || params.has('error');
  } catch {
    return false;
  }
}

/**
 * Start one hosted-login redirect even if React invokes startup twice in
 * development Strict Mode. Failed redirects clear the guard so the user can
 * retry after the configuration problem is fixed.
 * @param {() => Promise<void>} redirectToSignIn
 * @returns {Promise<void>}
 */
export function redirectToSignInOnce(redirectToSignIn) {
  if (!redirectPromise) {
    redirectPromise = Promise.resolve()
      .then(redirectToSignIn)
      .catch((error) => {
        redirectPromise = undefined;
        throw error;
      });
  }

  return redirectPromise;
}

export function resetSignInRedirectGuard() {
  redirectPromise = undefined;
}

/**
 * Determine the initial auth action. The caller owns the visible state update
 * so it can show "Redirecting" before waiting for browser navigation.
 * @param {object} options
 * @param {boolean} options.authEnabled
 * @param {() => Promise<string|null>} options.ensureSignedIn
 * @param {() => Promise<void>} options.redirectToSignIn
 * @param {string} [options.callbackUrl]
 * @returns {Promise<object>}
 */
export async function startAuthSession({
  authEnabled,
  ensureSignedIn,
  redirectToSignIn,
  callbackUrl,
}) {
  if (!authEnabled) return { status: 'disabled' };

  const token = await ensureSignedIn();
  if (token) return { status: 'signedIn', token };

  if (isOAuthCallbackUrl(callbackUrl)) {
    return {
      status: 'callbackError',
      error: 'Cognito sign-in did not complete. Start sign-in again.',
    };
  }

  return {
    status: 'redirecting',
    redirectPromise: redirectToSignInOnce(redirectToSignIn),
  };
}

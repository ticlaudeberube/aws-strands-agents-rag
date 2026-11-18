import {
  isOAuthCallbackUrl,
  startAuthSession,
  redirectToSignInOnce,
  resetSignInRedirectGuard,
} from './authStartup';

describe('Cognito auth startup', () => {
  beforeEach(() => {
    resetSignInRedirectGuard();
  });

  test('redirects once when auth is enabled without a session', async () => {
    const ensureSignedIn = jest.fn().mockResolvedValue(null);
    const redirectToSignIn = jest.fn().mockResolvedValue(undefined);

    const startup = await startAuthSession({
      authEnabled: true,
      ensureSignedIn,
      redirectToSignIn,
      callbackUrl: 'https://chat.example.com/',
    });

    expect(startup.status).toBe('redirecting');
    await startup.redirectPromise;
    expect(ensureSignedIn).toHaveBeenCalledTimes(1);
    expect(redirectToSignIn).toHaveBeenCalledTimes(1);
  });

  test('does not redirect when a valid session exists', async () => {
    const ensureSignedIn = jest.fn().mockResolvedValue('access-token');
    const redirectToSignIn = jest.fn();

    await expect(
      startAuthSession({
        authEnabled: true,
        ensureSignedIn,
        redirectToSignIn,
        callbackUrl: 'https://chat.example.com/',
      })
    ).resolves.toEqual({ status: 'signedIn', token: 'access-token' });
    expect(redirectToSignIn).not.toHaveBeenCalled();
  });

  test('stays signed in for a callback URL when a valid session exists', async () => {
    const ensureSignedIn = jest.fn().mockResolvedValue('access-token');
    const redirectToSignIn = jest.fn();

    await expect(
      startAuthSession({
        authEnabled: true,
        ensureSignedIn,
        redirectToSignIn,
        callbackUrl: 'https://chat.example.com/?code=callback-code&state=state',
      })
    ).resolves.toEqual({ status: 'signedIn', token: 'access-token' });
    expect(redirectToSignIn).not.toHaveBeenCalled();
  });

  test('does not start another redirect while handling an OAuth callback', async () => {
    const ensureSignedIn = jest.fn().mockResolvedValue(null);
    const redirectToSignIn = jest.fn();

    await expect(
      startAuthSession({
        authEnabled: true,
        ensureSignedIn,
        redirectToSignIn,
        callbackUrl: 'https://chat.example.com/?code=callback-code&state=state',
      })
    ).resolves.toEqual({
      status: 'callbackError',
      error: 'Cognito sign-in did not complete. Start sign-in again.',
    });
    expect(redirectToSignIn).not.toHaveBeenCalled();
    expect(isOAuthCallbackUrl('https://chat.example.com/?error=access_denied')).toBe(true);
  });

  test('leaves local mode unauthenticated', async () => {
    const ensureSignedIn = jest.fn();
    const redirectToSignIn = jest.fn();

    await expect(
      startAuthSession({
        authEnabled: false,
        ensureSignedIn,
        redirectToSignIn,
      })
    ).resolves.toEqual({ status: 'disabled' });
    expect(ensureSignedIn).not.toHaveBeenCalled();
    expect(redirectToSignIn).not.toHaveBeenCalled();
  });

  test('shares an in-flight redirect between startup callers', async () => {
    let resolveRedirect;
    const redirectToSignIn = jest.fn(
      () => new Promise((resolve) => { resolveRedirect = resolve; })
    );

    const first = redirectToSignInOnce(redirectToSignIn);
    const second = redirectToSignInOnce(redirectToSignIn);

    expect(first).toBe(second);
    await Promise.resolve();
    expect(redirectToSignIn).toHaveBeenCalledTimes(1);
    resolveRedirect();
    await first;
    expect(redirectToSignIn).toHaveBeenCalledTimes(1);
  });
});

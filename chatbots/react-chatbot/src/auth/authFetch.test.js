jest.mock('./cognito', () => ({
  refreshAccessToken: jest.fn(),
  redirectToSignIn: jest.fn(),
}));

describe('authenticated fetch', () => {
  const ORIGINAL_ENV = process.env;
  const ORIGINAL_FETCH = global.fetch;

  beforeEach(() => {
    jest.resetModules();
    jest.clearAllMocks();
    process.env = { ...ORIGINAL_ENV };
    delete process.env.REACT_APP_API_URL;
    delete process.env.REACT_APP_AUTH_ENABLED;
    delete process.env.REACT_APP_USER_POOL_ID;
    delete process.env.REACT_APP_USER_POOL_CLIENT_ID;
    global.fetch = jest.fn();
  });

  afterEach(() => {
    global.fetch = ORIGINAL_FETCH;
  });

  afterAll(() => {
    process.env = ORIGINAL_ENV;
  });

  function loadAuthFetch() {
    process.env.REACT_APP_API_URL = 'https://api.example.com/default';
    process.env.REACT_APP_AUTH_ENABLED = 'true';
    return {
      ...require('./authFetch'),
      ...require('./tokenStore'),
      cognito: require('./cognito'),
    };
  }

  test('sends the in-memory ID token as the bearer token', async () => {
    const { authFetch, setIdToken } = loadAuthFetch();
    setIdToken('id-token');
    global.fetch.mockResolvedValue({ status: 200 });

    await authFetch('https://api.example.com/default/chat', {
      method: 'POST',
    });

    expect(global.fetch).toHaveBeenCalledTimes(1);
    const [, requestInit] = global.fetch.mock.calls[0];
    expect(requestInit.headers.get('Authorization')).toBe('Bearer id-token');
  });

  test('refreshes once and retries with the refreshed ID token after a 401', async () => {
    const { authFetch, setIdToken, cognito } = loadAuthFetch();
    setIdToken('initial-id-token');
    cognito.refreshAccessToken.mockResolvedValue('refreshed-id-token');
    global.fetch
      .mockResolvedValueOnce({ status: 401 })
      .mockResolvedValueOnce({ status: 200 });

    const response = await authFetch('https://api.example.com/default/chat');

    expect(response.status).toBe(200);
    expect(cognito.refreshAccessToken).toHaveBeenCalledTimes(1);
    expect(cognito.refreshAccessToken).toHaveBeenCalledWith({ forceRefresh: true });
    expect(global.fetch).toHaveBeenCalledTimes(2);
    expect(global.fetch.mock.calls[0][1].headers.get('Authorization')).toBe(
      'Bearer initial-id-token'
    );
    expect(global.fetch.mock.calls[1][1].headers.get('Authorization')).toBe(
      'Bearer refreshed-id-token'
    );
  });

  test('passes through without an Authorization header in local mode', async () => {
    const { authFetch } = require('./authFetch');
    const requestInit = { method: 'POST' };
    global.fetch.mockResolvedValue({ status: 200 });

    await authFetch('http://localhost:8000/chat', requestInit);

    expect(global.fetch).toHaveBeenCalledWith('http://localhost:8000/chat', requestInit);
  });
});

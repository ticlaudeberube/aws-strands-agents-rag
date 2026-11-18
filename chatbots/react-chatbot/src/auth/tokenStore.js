// In-memory JWT token store (Requirement 7.4).
//
// The app's Cognito ID token is held only in module-scoped memory here. The
// REST API Cognito authorizer uses the ID token because the method has no
// configured custom authorization scopes. Amplify's token provider also uses
// in-memory storage, so a reload clears the refresh token and requires the
// user to sign in again.

/** @type {string | null} */
let idToken = null;

/**
 * Store the current ID token in memory.
 * @param {string | null} token
 */
export function setIdToken(token) {
  idToken = token || null;
}

/**
 * Read the current in-memory ID token.
 * @returns {string | null}
 */
export function getIdToken() {
  return idToken;
}

/** Clear the in-memory ID token (e.g. on sign-out or failed refresh). */
export function clearIdToken() {
  idToken = null;
}

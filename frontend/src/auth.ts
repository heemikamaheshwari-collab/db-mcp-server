// Login through Keycloak: OpenID Connect authorization code flow with PKCE.
// The browser never sees a password; it gets a short-lived access token that the API
// verifies on every request. Tokens live in sessionStorage (gone when the tab closes).
import { UserManager, WebStorageStateStore, type User } from "oidc-client-ts";

const origin = window.location.origin;

export const userManager = new UserManager({
  authority: import.meta.env.VITE_OIDC_AUTHORITY ?? "http://localhost:8080/realms/shop",
  client_id: import.meta.env.VITE_OIDC_CLIENT_ID ?? "shop-ui",
  redirect_uri: `${origin}/`,
  post_logout_redirect_uri: `${origin}/`,
  response_type: "code",
  scope: "openid profile",
  automaticSilentRenew: true, // uses the refresh token before the access token expires
  userStore: new WebStorageStateStore({ store: window.sessionStorage }),
});

/** Finish a login redirect if we are on one, then return the signed-in user (or null). */
export async function initAuth(): Promise<User | null> {
  const params = new URLSearchParams(window.location.search);
  if (params.has("code") && params.has("state")) {
    try {
      await userManager.signinRedirectCallback();
    } finally {
      window.history.replaceState({}, document.title, "/"); // drop ?code=... from the address bar
    }
  }
  const user = await userManager.getUser();
  return user && !user.expired ? user : null;
}

export const login = () => userManager.signinRedirect();
export const logout = () => userManager.signoutRedirect();

export async function accessToken(): Promise<string | null> {
  const user = await userManager.getUser();
  return user && !user.expired ? user.access_token : null;
}

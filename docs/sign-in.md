# Signing in with Google, GitHub and others

One sentence gives an app accounts that people can enter with an account they already have:

```plain
the app has accounts, signing in with "Google" and "GitHub".
```

The "Sign in" screen gets a link for each one, next to the email and password. Write `signing in only with "Google"` for an
app without passwords. Roles and a database go where they always do:

```plain
the app has accounts with the roles "admin" and "member", signing in with "Google" and "GitHub", in the database "app.db".
```

`"Google"`, `"GitHub"` and `"GitLab"` are known by name. Any other service that speaks OpenID Connect (Okta, Auth0, Keycloak,
your own) and says which emails are confirmed is named with its issuer address, and so is a GitHub Enterprise server:

```plain
the app has accounts, signing in with "Acme" at "https://login.acme.com" and "GitHub" at "https://github.acme.com".
```

## Before running

1. Register the app with each service, and give it this callback address, with your site's address and the name in
   lowercase (spaces become dashes):

   | Service | Where | Callback address |
   | --- | --- | --- |
   | Google | Google Cloud console, *APIs & Services*, *Credentials*, an OAuth client ID of the kind *Web application* | `https://example.com/sign-in/google/back` |
   | GitHub | *Settings*, *Developer settings*, *OAuth Apps* | `https://example.com/sign-in/github/back` |
   | GitLab | *Preferences*, *Applications*, with the scopes `openid` and `email` | `https://example.com/sign-in/gitlab/back` |
   | "Acme" | its own console, the authorization code flow | `https://example.com/sign-in/acme/back` |

   While developing, the address is `http://localhost:8080/sign-in/google/back`.
2. Put the two values it gives you in the environment, never in the program: `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`,
   `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`, `ACME_CLIENT_ID` and `ACME_CLIENT_SECRET` (a name of two words has an
   underscore: `ACME_LOGIN_CLIENT_ID`).
3. Set `PLAIN_PUBLIC_ORIGIN` to the site's address, like `https://example.com`. The callback address is made from it, never
   from what a browser sends.

If something is missing or a service refuses, the visitor reads that signing in didn't work, and the reason is written to
the program's error output. Codes, tokens and secrets are never written there.

## Who gets which account

- The first time, a person gets a new account with the email the service has confirmed. An email that is not confirmed is
  refused. The first account of the app gets the first role, every later one the last.
- After that the account is found by the person's ID at the service, so it stays theirs if their email there changes.
- If the app already has an account with that email, signing in with a service does **not** open it: the person signs in the
  way they did before, and presses "Connect GitHub" on the "Sign in" screen. Otherwise anyone who gets that address at some
  service could walk in.
- An ID at a service belongs to one account; connecting it to a second one is refused.

## What is checked

The program follows OpenID Connect's authorization code flow with PKCE, and GitHub's own version of it. Each attempt belongs
to one visitor and its `state` works once; the ID token must come from the named issuer, for this app, for this attempt, and
be in date. The token comes straight from the service over HTTPS, which is how the standard lets a program know who made it
(OpenID Connect Core 3.1.3.7), so its signature is not checked again. Addresses other than HTTPS are accepted only on this
computer. Signing in starts a new visit, so a cookie someone saw before is worth nothing.

## A code from the phone too

`the app has accounts with two-step sign-in, signing in with "Google".` adds a "Two-step sign-in" screen where each person can
turn on a code from an app on their phone. It is then asked after the service signs them in as well as after a password.
The [specification](../SPEC.md) says what is kept and how many tries there are.

An app with [email links](../SPEC.md) can have them too: an address the service confirmed counts as confirmed, so its owner needs no link.

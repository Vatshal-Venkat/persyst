import { lazy, Suspense, type ReactNode } from "react";
import { createBrowserRouter, Navigate, Outlet, RouterProvider, useLocation } from "react-router";

import { Loading } from "./components/ui/ui";
import { AuthProvider, useAuth } from "./lib/auth";
import {
  AcceptInvitePage,
  ChangePasswordPage,
  ForgotPasswordPage,
  ForgotTenantIdPage,
  LoginPage,
  RegisterPage,
  ResetPasswordPage,
} from "./routes/auth/pages";
import { ChatPage } from "./routes/chat/ChatPage";

// Admin-only and staff-only pages are split into their own chunks. The Connect layout itself
// stays in the main bundle so the top bar never disappears (and the mode pill can slide).
import { ConnectLayout } from "./routes/connect/ConnectLayout";

const ConnectorsPage = lazy(() => import("./routes/connect/ConnectorsPage").then((m) => ({ default: m.ConnectorsPage })));
const CatalogPage = lazy(() => import("./routes/connect/ConnectorsPage").then((m) => ({ default: m.CatalogPage })));
const RequestsPage = lazy(() => import("./routes/connect/ConnectorsPage").then((m) => ({ default: m.RequestsPage })));
const WizardPage = lazy(() => import("./routes/connect/WizardPage").then((m) => ({ default: m.WizardPage })));
const SourcePage = lazy(() => import("./routes/connect/SourcePage").then((m) => ({ default: m.SourcePage })));
const WelcomePage = lazy(() => import("./routes/connect/AdminPages").then((m) => ({ default: m.WelcomePage })));
const PeoplePage = lazy(() => import("./routes/connect/AdminPages").then((m) => ({ default: m.PeoplePage })));
const UsagePage = lazy(() => import("./routes/connect/AdminPages").then((m) => ({ default: m.UsagePage })));
const AuditPage = lazy(() => import("./routes/connect/AdminPages").then((m) => ({ default: m.AuditPage })));
const PlatformApp = lazy(() => import("./routes/platform/PlatformApp").then((m) => ({ default: m.PlatformApp })));

function Centered({ children }: { children: ReactNode }) {
  return <div className="column">{children}</div>;
}

function Lazy({ children }: { children: ReactNode }) {
  return (
    <Suspense
      fallback={
        <div className="lazy-loading">
          <Loading />
        </div>
      }
    >
      {children}
    </Suspense>
  );
}

/** Signed-in area. Redirects to login, or to the forced password change. */
function RequireAuth() {
  const { me, loading } = useAuth();
  const location = useLocation();
  if (loading)
    return (
      <Centered>
        <Loading />
      </Centered>
    );
  if (!me) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  if (me.user.must_change_password && location.pathname !== "/change-password") return <Navigate to="/change-password" replace />;
  return <Outlet />;
}

function RequireAdmin() {
  const { me } = useAuth();
  if (me?.user.role !== "admin") return <Navigate to="/" replace />;
  return <Outlet />;
}

/** Public auth pages: bounce signed-in users to the app. */
function PublicOnly() {
  const { me, loading } = useAuth();
  if (loading) return null;
  if (me) return <Navigate to="/" replace />;
  return <Outlet />;
}

const router = createBrowserRouter([
  {
    path: "/platform/*",
    element: (
      <Lazy>
        <PlatformApp />
      </Lazy>
    ),
  },
  { path: "/reset-password", element: <ResetPasswordPage /> },
  { path: "/accept-invite", element: <AcceptInvitePage /> },
  {
    element: <PublicOnly />,
    children: [
      { path: "/login", element: <LoginPage /> },
      { path: "/register", element: <RegisterPage /> },
      { path: "/forgot-password", element: <ForgotPasswordPage /> },
      { path: "/forgot-tenant-id", element: <ForgotTenantIdPage /> },
    ],
  },
  {
    element: <RequireAuth />,
    children: [
      { path: "/", element: <ChatPage /> },
      { path: "/c/:conversationId", element: <ChatPage /> },
      { path: "/change-password", element: <ChangePasswordPage /> },
      {
        element: <RequireAdmin />,
        children: [
          {
            path: "/connect",
            element: <ConnectLayout />,
            children: [
              { index: true, element: <Lazy><ConnectorsPage /></Lazy> },
              { path: "welcome", element: <Lazy><WelcomePage /></Lazy> },
              { path: "new", element: <Lazy><CatalogPage /></Lazy> },
              { path: "new/:presetId", element: <Lazy><WizardPage /></Lazy> },
              { path: "sources/:sourceId", element: <Lazy><SourcePage /></Lazy> },
              { path: "requests", element: <Lazy><RequestsPage /></Lazy> },
              { path: "users", element: <Lazy><PeoplePage /></Lazy> },
              { path: "usage", element: <Lazy><UsagePage /></Lazy> },
              { path: "audit", element: <Lazy><AuditPage /></Lazy> },
            ],
          },
        ],
      },
    ],
  },
  { path: "*", element: <Navigate to="/" replace /> },
]);

export function App() {
  return (
    <AuthProvider>
      <RouterProvider router={router} />
    </AuthProvider>
  );
}

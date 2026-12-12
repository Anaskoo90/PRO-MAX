import { Link } from "react-router-dom";

/** Any address the app does not know: say so, and offer a way back. */
export function NotFoundPage() {
  return (
    <div>
      <h1>Page not found</h1>
      <p>This page doesn't exist, or the link is out of date.</p>
      <Link to="/">Go to the dashboard</Link>
    </div>
  );
}

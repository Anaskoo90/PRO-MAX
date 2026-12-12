import { Link } from "react-router-dom";
import { T } from "../i18n/I18n";

/** Any address the app does not know: say so, and offer a way back. */
export function NotFoundPage() {
  return (
    <div>
      <h1><T>Page not found</T></h1>
      <p><T>This page doesn't exist, or the link is out of date.</T></p>
      <Link to="/"><T>Go to the dashboard</T></Link>
    </div>
  );
}

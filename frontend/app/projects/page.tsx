import { redirect } from "next/navigation";

/** Send the former projects landing URL to the new main page. */
export default function ProjectsLandingRedirect() {
  redirect("/");
}

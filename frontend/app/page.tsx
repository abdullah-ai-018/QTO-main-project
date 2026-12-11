import { redirect } from "next/navigation";

/** The front door: there is no login, so it goes straight to the home page, where the plans are uploaded. */
export default function Home() {
  redirect("/home");
}

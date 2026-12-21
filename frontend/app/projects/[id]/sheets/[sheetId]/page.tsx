import { redirect } from "next/navigation";

/** The old plan address (before trades existed). Bookmarks and links keep working: they open the drywall screen. */
export default async function OldSheetPage({ params, searchParams }: {
  params: Promise<{ id: string; sheetId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { id, sheetId } = await params;
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(await searchParams)) {
    for (const v of Array.isArray(value) ? value : value === undefined ? [] : [value]) query.append(key, v);
  }
  const suffix = query.toString();
  redirect(`/projects/${id}/drywall/sheets/${sheetId}${suffix ? `?${suffix}` : ""}`);
}

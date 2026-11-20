import QtoAssistant from "@/components/assistant/QtoAssistant";

/** Everything under a project (overview, sheets, comparison) gets the corner assistant. */
export default function ProjectLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      {children}
      <QtoAssistant />
    </>
  );
}

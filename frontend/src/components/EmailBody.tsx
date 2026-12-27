const LINK = /(?:([^:\n]{1,40}): )?(https?:\/\/\S+)/;

/** Shows the email the way the customer sees it: "View and pay: https://…" becomes a named link. */
export function EmailBody({ text }: { text: string }) {
  return (
    <div className="space-y-3 text-[0.95rem]">
      {text.split("\n\n").map((paragraph, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: the text never changes order
        <p key={index} className="whitespace-pre-wrap break-words">
          {paragraph.split("\n").map((line, row) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: the text never changes order
            <Line key={row} text={line} first={row === 0} />
          ))}
        </p>
      ))}
    </div>
  );
}

function Line({ text, first }: { text: string; first: boolean }) {
  const link = text.match(LINK);
  return (
    <>
      {!first && "\n"}
      {link?.[2] ? (
        <a
          href={link[2]}
          target="_blank"
          rel="noreferrer"
          className="text-accent-ink underline underline-offset-2"
        >
          {link[1] ?? link[2]}
        </a>
      ) : (
        text
      )}
    </>
  );
}

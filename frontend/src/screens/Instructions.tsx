import { useInstructions } from "../api/client";
import { Composer, InstructionCard } from "../components/Composer";
import { Card, Loaded, PageTitle } from "../components/ui";

const EXAMPLES = [
  "I need $12,000 for payroll next Wednesday",
  "Leave Elm Dental alone until Friday",
  "Ask me before anything over $5,000",
  "Be more direct",
];

export function Instructions() {
  return (
    <>
      <PageTitle note="Write what you want in your own words. I’ll show what I understood before anything changes.">
        Instructions
      </PageTitle>
      <Card className="mb-6">
        <Composer label="What should I do?" examples={EXAMPLES} />
      </Card>
      <Loaded query={useInstructions()}>
        {(instructions) => (
          <ul className="space-y-3">
            {instructions.map((instruction) => (
              <li key={instruction.id}>
                <InstructionCard instruction={instruction} />
              </li>
            ))}
          </ul>
        )}
      </Loaded>
    </>
  );
}

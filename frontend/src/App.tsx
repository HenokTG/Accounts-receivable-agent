import { Route, Routes } from "react-router";
import { useSession } from "./api/client";
import { Layout } from "./components/Layout";
import { Empty, Loaded } from "./components/ui";
import { CasePage } from "./screens/CasePage";
import { Cases } from "./screens/Cases";
import { CustomerPage } from "./screens/CustomerPage";
import { CustomerSide } from "./screens/CustomerSide";
import { Customers } from "./screens/Customers";
import { Instructions } from "./screens/Instructions";
import { Pay } from "./screens/Pay";
import { PlanPage } from "./screens/PlanPage";
import { Settings } from "./screens/Settings";
import { SignIn } from "./screens/SignIn";
import { Today } from "./screens/Today";

export function App() {
  return (
    <Routes>
      <Route path="/plan/:token" element={<PlanPage />} />
      <Route path="/pay/:id" element={<Pay />} />
      <Route path="*" element={<OwnerApp />} />
    </Routes>
  );
}

function OwnerApp() {
  const session = useSession();
  return (
    <Loaded query={session}>
      {(current) =>
        current.signed_in ? (
          <Routes>
            <Route element={<Layout session={current} />}>
              <Route index element={<Today />} />
              <Route path="cases" element={<Cases />} />
              <Route path="cases/:id" element={<CasePage />} />
              <Route path="customers" element={<Customers />} />
              <Route path="customers/:id" element={<CustomerPage />} />
              <Route path="instructions" element={<Instructions />} />
              <Route path="settings" element={<Settings />} />
              <Route path="customer-side" element={<CustomerSide />} />
              <Route path="*" element={<Empty title="There is no such page" />} />
            </Route>
          </Routes>
        ) : (
          <SignIn agencyName={current.agency_name} />
        )
      }
    </Loaded>
  );
}

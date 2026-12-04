import "../../assets/frontend/styles/workbench.css";
import "../../assets/frontend/styles/pipeline.css";
import { createWorkbench } from "./app/workbench";

const root = document.querySelector<HTMLDivElement>("#app");
if (!root) throw new Error("Workbench mount element is missing");
void createWorkbench(root);

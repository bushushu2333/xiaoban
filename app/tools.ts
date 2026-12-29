// Only authenticated private turns start this Pi extension. No TCP listener or arbitrary shell.
import { Socket } from "node:net";
import { createInterface } from "node:readline";

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
export default function (pi: ExtensionAPI) {
  const fd = Number(process.env.ZZ_PIPE);
  const socket = new Socket({fd, readable:true,writable:true});
  socket.unref();
  const waiting = new Map();
  const lines = createInterface({input:socket});
  lines.on("line", line => {
    const r=JSON.parse(line); const resolve=waiting.get(r.id);
    if (resolve) {waiting.delete(r.id); if (!waiting.size) socket.unref(); resolve(r);}
  });
  socket.on("error",()=>{});
  for (const spec of JSON.parse(process.env.ZZ_SCHEMAS_JSON!)) {
    const f=spec.function;
    pi.registerTool({name:f.name,label:f.name,description:f.description,parameters:f.parameters,
      async execute(id,args) {
        const r:any=await new Promise(resolve=>{
          socket.ref(); waiting.set(id,resolve); socket.write(JSON.stringify({id,name:f.name,args})+"\n");
        });
        return {content:[{type:"text",text:r.content}],details:{},terminate:r.stop===true};
      }
    });
  }
}

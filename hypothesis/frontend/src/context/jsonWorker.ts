import { fuzzjsonReviver } from "src/utils/fuzzjson"

self.onmessage = (event: MessageEvent<string>) => {
  self.postMessage(JSON.parse(event.data, fuzzjsonReviver))
}

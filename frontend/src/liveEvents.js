export function consumeSseChunk(buffer, chunk) {
  const normalized = `${buffer}${chunk}`.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const blocks = normalized.split("\n\n");
  const remainder = blocks.pop() || "";
  const messages = [];

  for (const block of blocks) {
    const message = { event: "message", id: "", data: "" };
    for (const line of block.split("\n")) {
      if (!line || line.startsWith(":")) continue;
      const separator = line.indexOf(":");
      const field = separator < 0 ? line : line.slice(0, separator);
      const value = separator < 0 ? "" : line.slice(separator + 1).replace(/^ /, "");
      if (field === "event") message.event = value;
      if (field === "id" && !value.includes("\0")) message.id = value;
      if (field === "data") message.data += `${message.data ? "\n" : ""}${value}`;
    }
    if (message.data) messages.push(message);
  }
  return { buffer: remainder, messages };
}

export function rememberEvent(state, eventId, maxSize = 5000) {
  if (!eventId || state.ids.has(eventId)) return false;
  state.ids.add(eventId);
  state.order.push(eventId);
  while (state.order.length > maxSize) {
    state.ids.delete(state.order.shift());
  }
  return true;
}

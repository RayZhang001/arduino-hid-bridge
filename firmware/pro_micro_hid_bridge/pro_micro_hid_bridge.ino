#include <Keyboard.h>
#include <avr/pgmspace.h>
#include <ctype.h>
#include <stdlib.h>
#include <string.h>

// ATmega32U4 Pro Micro:
//   Serial  = USB CDC (back to whatever PC the Pro Micro USB-C is plugged into)
//   Serial1 = Hardware UART on Pin 0 (RX1) and Pin 1 (TX1) -> connect to CH340E

static const unsigned long BAUD_RATE = 115200;
static const size_t MAX_LINE_LEN = 512;
static const size_t MAX_COMBO_MODS = 5;
static const unsigned int DEFAULT_CHAR_DELAY_MS = 4;
static const unsigned int MAX_CHAR_DELAY_MS = 500;
static const unsigned long MAX_DELAY_MS = 10000;

struct KeyEntry {
  char name[14];
  uint8_t code;
};

struct ComboAlias {
  char name[18];
  char spec[20];
};

struct ConsumerEntry {
  char name[16];
  uint16_t usage;
};

static const uint8_t _consumerReportDescriptor[] PROGMEM = {
    0x05, 0x0C,        // USAGE_PAGE (Consumer Devices)
    0x09, 0x01,        // USAGE (Consumer Control)
    0xA1, 0x01,        // COLLECTION (Application)
    0x85, 0x03,        //   REPORT_ID (3)
    0x15, 0x00,        //   LOGICAL_MINIMUM (0)
    0x26, 0xFF, 0x03,  //   LOGICAL_MAXIMUM (0x03FF)
    0x19, 0x00,        //   USAGE_MINIMUM (0)
    0x2A, 0xFF, 0x03,  //   USAGE_MAXIMUM (0x03FF)
    0x75, 0x10,        //   REPORT_SIZE (16)
    0x95, 0x01,        //   REPORT_COUNT (1)
    0x81, 0x00,        //   INPUT (Data,Ary,Abs)
    0xC0,              // END_COLLECTION
};

// Registers Report ID 3 before main() attaches USB so Windows enumerates Consumer Control.
struct ConsumerHidRegistrar {
  ConsumerHidRegistrar() {
    static HIDSubDescriptor node(_consumerReportDescriptor, sizeof(_consumerReportDescriptor));
    HID().AppendDescriptor(&node);
  }
} consumerHidRegistrar;

static const KeyEntry SINGLE_KEYS[] PROGMEM = {
    {"ENTER", KEY_RETURN},
    {"RETURN", KEY_RETURN},
    {"TAB", KEY_TAB},
    {"ESC", KEY_ESC},
    {"ESCAPE", KEY_ESC},
    {"BACKSPACE", KEY_BACKSPACE},
    {"BKSP", KEY_BACKSPACE},
    {"DELETE", KEY_DELETE},
    {"DEL", KEY_DELETE},
    {"INSERT", KEY_INSERT},
    {"INS", KEY_INSERT},
    {"SPACE", ' '},
    {"PLUS", '+'},
    {"UP", KEY_UP_ARROW},
    {"DOWN", KEY_DOWN_ARROW},
    {"LEFT", KEY_LEFT_ARROW},
    {"RIGHT", KEY_RIGHT_ARROW},
    {"HOME", KEY_HOME},
    {"END", KEY_END},
    {"PAGEUP", KEY_PAGE_UP},
    {"PGUP", KEY_PAGE_UP},
    {"PAGEDOWN", KEY_PAGE_DOWN},
    {"PGDN", KEY_PAGE_DOWN},
    {"PRINTSCREEN", KEY_PRINT_SCREEN},
    {"PRTSC", KEY_PRINT_SCREEN},
    {"SYSRQ", KEY_PRINT_SCREEN},
    {"PAUSE", KEY_PAUSE},
    {"BREAK", KEY_PAUSE},
    {"CAPSLOCK", KEY_CAPS_LOCK},
    {"NUMLOCK", KEY_NUM_LOCK},
    {"SCROLLLOCK", KEY_SCROLL_LOCK},
    {"WIN", KEY_LEFT_GUI},
    {"LWIN", KEY_LEFT_GUI},
    {"GUI", KEY_LEFT_GUI},
    {"SUPER", KEY_LEFT_GUI},
    {"RWIN", KEY_RIGHT_GUI},
    {"RGUI", KEY_RIGHT_GUI},
    {"MENU", KEY_MENU},
    {"APP", KEY_MENU},
    {"F1", KEY_F1},
    {"F2", KEY_F2},
    {"F3", KEY_F3},
    {"F4", KEY_F4},
    {"F5", KEY_F5},
    {"F6", KEY_F6},
    {"F7", KEY_F7},
    {"F8", KEY_F8},
    {"F9", KEY_F9},
    {"F10", KEY_F10},
    {"F11", KEY_F11},
    {"F12", KEY_F12},
};

static const KeyEntry MODIFIERS[] PROGMEM = {
    {"CTRL", KEY_LEFT_CTRL},
    {"LCTRL", KEY_LEFT_CTRL},
    {"CONTROL", KEY_LEFT_CTRL},
    {"RCTRL", KEY_RIGHT_CTRL},
    {"SHIFT", KEY_LEFT_SHIFT},
    {"LSHIFT", KEY_LEFT_SHIFT},
    {"RSHIFT", KEY_RIGHT_SHIFT},
    {"ALT", KEY_LEFT_ALT},
    {"LALT", KEY_LEFT_ALT},
    {"RALT", KEY_RIGHT_ALT},
    {"WIN", KEY_LEFT_GUI},
    {"LWIN", KEY_LEFT_GUI},
    {"GUI", KEY_LEFT_GUI},
    {"LGUI", KEY_LEFT_GUI},
    {"SUPER", KEY_LEFT_GUI},
    {"RWIN", KEY_RIGHT_GUI},
    {"RGUI", KEY_RIGHT_GUI},
};

static const ComboAlias PRESET_COMBOS[] PROGMEM = {
    {"CTRL_C", "CTRL+c"},
    {"CTRL_V", "CTRL+v"},
    {"CTRL_X", "CTRL+x"},
    {"CTRL_Z", "CTRL+z"},
    {"CTRL_A", "CTRL+a"},
    {"ALT_TAB", "ALT+TAB"},
    {"ALT_F4", "ALT+F4"},
    {"WIN_R", "WIN+r"},
    {"WIN_X", "WIN+x"},
    {"CTRL_ALT_DEL", "CTRL+ALT+DEL"},
    {"CTRL_SHIFT_ESC", "CTRL+SHIFT+ESC"},
    {"CTRL_SHIFT_ENTER", "CTRL+SHIFT+ENTER"},
};

static const ConsumerEntry CONSUMER_KEYS[] PROGMEM = {
    {"MUTE", 0x00E2},
    {"VOL_MUTE", 0x00E2},
    {"VOL_UP", 0x00E9},
    {"VOLUME_UP", 0x00E9},
    {"VOL_DOWN", 0x00EA},
    {"VOLUME_DOWN", 0x00EA},
    {"PLAY_PAUSE", 0x00CD},
    {"PLAY", 0x00CD},
    {"STOP", 0x00B7},
    {"NEXT", 0x00B5},
    {"NEXT_TRACK", 0x00B5},
    {"PREV", 0x00B6},
    {"PREV_TRACK", 0x00B6},
    {"FFWD", 0x00B3},
    {"REWIND", 0x00B4},
    {"CALC", 0x0192},
    {"CALCULATOR", 0x0192},
    {"MAIL", 0x018A},
    {"BROWSER_HOME", 0x0223},
    {"BROWSER_BACK", 0x0224},
    {"BROWSER_FORWARD", 0x0225},
    {"BROWSER_REFRESH", 0x0227},
    {"BROWSER_SEARCH", 0x0221},
    {"BRIGHTNESS_UP", 0x006F},
    {"BRIGHTNESS_DOWN", 0x0070},
};

char cmdBuffer[MAX_LINE_LEN];
size_t cmdLen = 0;
bool lineTooLong = false;
unsigned int charDelayMs = DEFAULT_CHAR_DELAY_MS;

uint8_t lookupTableKeyP(const KeyEntry* table, size_t count, const char* name) {
  for (size_t i = 0; i < count; i++) {
    if (strcasecmp_P(name, table[i].name) == 0) {
      return pgm_read_byte(&table[i].code);
    }
  }
  return 0;
}

uint8_t resolveKeyToken(const char* token) {
  if (token == nullptr || token[0] == '\0') {
    return 0;
  }
  if (token[1] == '\0') {
    return (uint8_t)token[0];
  }
  return lookupTableKeyP(SINGLE_KEYS, sizeof(SINGLE_KEYS) / sizeof(SINGLE_KEYS[0]), token);
}

bool parseUnsignedBounded(const char* str, unsigned long maxVal, unsigned long* outVal) {
  if (str == nullptr || *str == '\0') {
    return false;
  }
  unsigned long val = 0;
  for (const char* p = str; *p != '\0'; p++) {
    if (!isdigit((unsigned char)*p)) {
      return false;
    }
    unsigned long digit = (unsigned long)(*p - '0');
    if (val > (maxVal - digit) / 10) {
      val = maxVal;
      // Validate remaining chars are digits so trailing garbage fails cleanly.
      for (const char* q = p + 1; *q != '\0'; q++) {
        if (!isdigit((unsigned char)*q)) {
          return false;
        }
      }
      break;
    }
    val = val * 10 + digit;
  }
  *outVal = val;
  return true;
}

int decodeBase64Char(char c) {
  if (c >= 'A' && c <= 'Z') return c - 'A';
  if (c >= 'a' && c <= 'z') return c - 'a' + 26;
  if (c >= '0' && c <= '9') return c - '0' + 52;
  if (c == '+') return 62;
  if (c == '/') return 63;
  return -1;
}

// Decodes Base64 in-place so large payloads do not allocate a second stack buffer.
bool decodeBase64InPlace(char* buf, size_t* outLen) {
  size_t len = strlen(buf);
  if (len % 4 != 0) {
    return false;
  }
  uint8_t* dst = (uint8_t*)buf;
  size_t out = 0;
  for (size_t i = 0; i < len; i += 4) {
    int v0 = decodeBase64Char(buf[i]);
    int v1 = decodeBase64Char(buf[i + 1]);
    if (v0 < 0 || v1 < 0) {
      return false;
    }
    bool pad2 = (buf[i + 2] == '=');
    bool pad3 = (buf[i + 3] == '=');
    if (pad2 && !pad3) {
      return false;
    }
    if ((pad2 || pad3) && (i + 4 != len)) {
      return false;
    }
    int v2 = pad2 ? 0 : decodeBase64Char(buf[i + 2]);
    int v3 = pad3 ? 0 : decodeBase64Char(buf[i + 3]);
    if (v2 < 0 || v3 < 0) {
      return false;
    }
    dst[out++] = (uint8_t)((v0 << 2) | (v1 >> 4));
    if (!pad2) {
      dst[out++] = (uint8_t)(((v1 & 0x0F) << 4) | (v2 >> 2));
    }
    if (!pad3) {
      dst[out++] = (uint8_t)(((v2 & 0x03) << 6) | v3);
    }
  }
  *outLen = out;
  return true;
}

void typeBytesSafe(const uint8_t* data, size_t len) {
  for (size_t i = 0; i < len; i++) {
    uint8_t b = data[i];
    // Skip CR so CRLF strings only emit a single Return from LF.
    if (b == '\r') {
      continue;
    }
    // Arduino's US _asciimap maps 0x09 ('\t') to 0, so map explicitly to KEY_TAB.
    if (b == '\t') {
      b = KEY_TAB;
    } else if (b == '\n') {
      b = KEY_RETURN;
    }
    Keyboard.write(b);
    if (charDelayMs > 0) {
      delay(charDelayMs);
    }
  }
}

void tapKey(uint8_t key) {
  Keyboard.press(key);
  delay(20);
  Keyboard.release(key);
}

void tapCombo(const uint8_t* mods, size_t modCount, uint8_t key) {
  for (size_t i = 0; i < modCount; i++) {
    Keyboard.press(mods[i]);
    delay(10);
  }
  Keyboard.press(key);
  delay(25);
  Keyboard.releaseAll();
}

// Parses '+'-separated modifiers + key in-place, mutating spec.
bool handleComboSpec(char* spec) {
  if (spec == nullptr || spec[0] == '\0') {
    return false;
  }

  const char* tokens[MAX_COMBO_MODS + 1];
  size_t tokenCount = 0;
  char* start = spec;
  for (char* p = spec;; p++) {
    if (*p == '+' || *p == '\0') {
      bool atEnd = (*p == '\0');
      *p = '\0';
      if (*start == '\0' || tokenCount > MAX_COMBO_MODS) {
        return false;
      }
      tokens[tokenCount++] = start;
      if (atEnd) {
        break;
      }
      start = p + 1;
    }
  }
  if (tokenCount == 0) {
    return false;
  }

  uint8_t mods[MAX_COMBO_MODS];
  size_t modCount = tokenCount - 1;
  for (size_t i = 0; i < modCount; i++) {
    uint8_t modCode = lookupTableKeyP(MODIFIERS, sizeof(MODIFIERS) / sizeof(MODIFIERS[0]), tokens[i]);
    if (modCode == 0) {
      return false;
    }
    mods[i] = modCode;
  }

  uint8_t keyCode = resolveKeyToken(tokens[tokenCount - 1]);
  if (keyCode == 0) {
    return false;
  }

  if (modCount == 0) {
    tapKey(keyCode);
  } else {
    tapCombo(mods, modCount, keyCode);
  }
  return true;
}

int hexNibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

bool parseHexByte(const char* p, uint8_t* out) {
  int hi = hexNibble(p[0]);
  int lo = hexNibble(p[1]);
  if (hi < 0 || lo < 0) {
    return false;
  }
  *out = (uint8_t)((hi << 4) | lo);
  return true;
}

void sendConsumerReport(uint16_t usage) {
  uint8_t buf[2] = {(uint8_t)(usage & 0xFF), (uint8_t)((usage >> 8) & 0xFF)};
  HID().SendReport(3, buf, sizeof(buf));
}

bool parseConsumerUsage(const char* name, uint16_t* outUsage) {
  if (name == nullptr || name[0] == '\0') {
    return false;
  }
  for (size_t i = 0; i < sizeof(CONSUMER_KEYS) / sizeof(CONSUMER_KEYS[0]); i++) {
    if (strcasecmp_P(name, CONSUMER_KEYS[i].name) == 0) {
      *outUsage = pgm_read_word(&CONSUMER_KEYS[i].usage);
      return true;
    }
  }
  if (strncmp(name, "0x", 2) == 0 || strncmp(name, "0X", 2) == 0) {
    const char* p = name + 2;
    if (*p == '\0' || strlen(p) > 4) {
      return false;
    }
    uint16_t val = 0;
    for (; *p != '\0'; p++) {
      int nib = hexNibble(*p);
      if (nib < 0) {
        return false;
      }
      val = (uint16_t)((val << 4) | nib);
    }
    if (val > 0x03FF) {
      return false;
    }
    *outUsage = val;
    return true;
  }
  return false;
}

bool handleMediaCommand(const char* name) {
  uint16_t usage = 0;
  if (!parseConsumerUsage(name, &usage) || usage == 0) {
    return false;
  }
  sendConsumerReport(usage);
  delay(20);
  sendConsumerReport(0);
  return true;
}

bool handleKeyCommand(const char* name) {
  uint8_t keyCode = lookupTableKeyP(SINGLE_KEYS, sizeof(SINGLE_KEYS) / sizeof(SINGLE_KEYS[0]), name);
  if (keyCode != 0) {
    tapKey(keyCode);
    return true;
  }
  for (size_t i = 0; i < sizeof(PRESET_COMBOS) / sizeof(PRESET_COMBOS[0]); i++) {
    if (strcasecmp_P(name, PRESET_COMBOS[i].name) == 0) {
      char specBuf[sizeof(PRESET_COMBOS[0].spec)];
      strcpy_P(specBuf, PRESET_COMBOS[i].spec);
      return handleComboSpec(specBuf);
    }
  }
  return handleMediaCommand(name);
}

// Sends a raw 8-byte USB HID Boot keyboard report: MM[:K0,K1,...] (hex bytes).
bool handleReportCommand(const char* spec) {
  if (spec == nullptr || strlen(spec) < 2) {
    return false;
  }
  KeyReport report = {0, 0, {0, 0, 0, 0, 0, 0}};
  if (!parseHexByte(spec, &report.modifiers)) {
    return false;
  }
  const char* cursor = spec + 2;
  if (*cursor == '\0') {
    HID().SendReport(2, &report, sizeof(KeyReport));
    return true;
  }
  if (*cursor != ':') {
    return false;
  }
  cursor++;
  if (*cursor == '\0') {
    HID().SendReport(2, &report, sizeof(KeyReport));
    return true;
  }
  size_t count = 0;
  while (true) {
    if (count >= 6 || strlen(cursor) < 2) {
      return false;
    }
    uint8_t usage = 0;
    if (!parseHexByte(cursor, &usage) || usage > 0x73) {
      return false;
    }
    report.keys[count++] = usage;
    cursor += 2;
    if (*cursor == '\0') {
      break;
    }
    if (*cursor != ',') {
      return false;
    }
    cursor++;
  }
  HID().SendReport(2, &report, sizeof(KeyReport));
  return true;
}

bool handleConsumerReportCommand(const char* spec) {
  if (spec == nullptr || strlen(spec) != 4) {
    return false;
  }
  uint8_t hi = 0;
  uint8_t lo = 0;
  if (!parseHexByte(spec, &hi) || !parseHexByte(spec + 2, &lo)) {
    return false;
  }
  uint16_t usage = (uint16_t)(((uint16_t)hi << 8) | lo);
  if (usage > 0x03FF) {
    return false;
  }
  sendConsumerReport(usage);
  return true;
}

void processLine(char* line) {
  if (line[0] == '\0') {
    return;
  }

  if (strcmp(line, "PING") == 0) {
    Serial1.println("PONG");
    return;
  }

  if (strncmp(line, "TEXT:", 5) == 0) {
    const char* text = line + 5;
    typeBytesSafe((const uint8_t*)text, strlen(text));
    Serial1.println("OK");
    return;
  }

  if (strncmp(line, "B64:", 4) == 0) {
    char* b64 = line + 4;
    size_t decodedLen = 0;
    if (!decodeBase64InPlace(b64, &decodedLen)) {
      Serial1.println("ERR:INVALID_B64");
      return;
    }
    typeBytesSafe((const uint8_t*)b64, decodedLen);
    Serial1.println("OK");
    return;
  }

  if (strncmp(line, "KEY:", 4) == 0) {
    if (handleKeyCommand(line + 4)) {
      Serial1.println("OK");
    } else {
      Serial1.println("ERR:UNKNOWN_KEY");
    }
    return;
  }

  if (strncmp(line, "COMBO:", 6) == 0) {
    if (handleComboSpec(line + 6)) {
      Serial1.println("OK");
    } else {
      Serial1.println("ERR:INVALID_COMBO");
    }
    return;
  }

  if (strncmp(line, "REPORT:", 7) == 0) {
    if (handleReportCommand(line + 7)) {
      Serial1.println("OK");
    } else {
      Serial1.println("ERR:INVALID_ARG");
    }
    return;
  }

  if (strncmp(line, "MEDIA:", 6) == 0) {
    if (handleMediaCommand(line + 6)) {
      Serial1.println("OK");
    } else {
      Serial1.println("ERR:UNKNOWN_KEY");
    }
    return;
  }

  if (strncmp(line, "CREPORT:", 8) == 0) {
    if (handleConsumerReportCommand(line + 8)) {
      Serial1.println("OK");
    } else {
      Serial1.println("ERR:INVALID_ARG");
    }
    return;
  }

  if (strncmp(line, "DELAY:", 6) == 0) {
    unsigned long ms = 0;
    if (!parseUnsignedBounded(line + 6, MAX_DELAY_MS, &ms)) {
      Serial1.println("ERR:INVALID_ARG");
      return;
    }
    delay(ms);
    Serial1.println("OK");
    return;
  }

  if (strncmp(line, "CHAR_DELAY:", 11) == 0) {
    unsigned long ms = 0;
    if (!parseUnsignedBounded(line + 11, MAX_CHAR_DELAY_MS, &ms)) {
      Serial1.println("ERR:INVALID_ARG");
      return;
    }
    charDelayMs = (unsigned int)ms;
    Serial1.println("OK");
    return;
  }

  Serial1.println("ERR:UNKNOWN_CMD");
}

void setup() {
  Serial1.begin(BAUD_RATE);
  Keyboard.begin();
}

void loop() {
  while (Serial1.available() > 0) {
    char c = (char)Serial1.read();
    if (c == '\r') {
      continue;
    }
    if (c == '\n') {
      if (lineTooLong) {
        cmdLen = 0;
        lineTooLong = false;
        Serial1.println("ERR:LINE_TOO_LONG");
      } else {
        cmdBuffer[cmdLen] = '\0';
        processLine(cmdBuffer);
        cmdLen = 0;
      }
    } else if (cmdLen < MAX_LINE_LEN - 1) {
      cmdBuffer[cmdLen++] = c;
    } else {
      lineTooLong = true;
    }
  }
}

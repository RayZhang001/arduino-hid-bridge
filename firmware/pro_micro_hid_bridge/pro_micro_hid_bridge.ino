#include <Keyboard.h>

// ATmega32U4 Pro Micro:
//   Serial  = USB CDC (back to whatever PC the Pro Micro USB-C is plugged into)
//   Serial1 = Hardware UART on Pin 0 (RX1) and Pin 1 (TX1) -> connect to CH340E

static const unsigned long BAUD_RATE = 115200;
static const size_t MAX_LINE_LEN = 512;
static const unsigned int CHAR_DELAY_MS = 4;

char cmdBuffer[MAX_LINE_LEN];
size_t cmdLen = 0;

void typeTextSafe(const char* text) {
  for (size_t i = 0; text[i] != '\0'; i++) {
    Keyboard.write((uint8_t)text[i]);
    delay(CHAR_DELAY_MS);
  }
}

void tapKey(uint8_t key) {
  Keyboard.press(key);
  delay(20);
  Keyboard.release(key);
}

void tapCombo2(uint8_t mod, uint8_t key) {
  Keyboard.press(mod);
  delay(10);
  Keyboard.press(key);
  delay(25);
  Keyboard.releaseAll();
}

void tapCombo3(uint8_t mod1, uint8_t mod2, uint8_t key) {
  Keyboard.press(mod1);
  delay(10);
  Keyboard.press(mod2);
  delay(10);
  Keyboard.press(key);
  delay(30);
  Keyboard.releaseAll();
}

bool handleKeyCommand(const char* name) {
  if (strcmp(name, "ENTER") == 0 || strcmp(name, "RETURN") == 0) {
    tapKey(KEY_RETURN);
  } else if (strcmp(name, "TAB") == 0) {
    tapKey(KEY_TAB);
  } else if (strcmp(name, "ESC") == 0) {
    tapKey(KEY_ESC);
  } else if (strcmp(name, "BACKSPACE") == 0) {
    tapKey(KEY_BACKSPACE);
  } else if (strcmp(name, "DELETE") == 0) {
    tapKey(KEY_DELETE);
  } else if (strcmp(name, "SPACE") == 0) {
    tapKey(' ');
  } else if (strcmp(name, "UP") == 0) {
    tapKey(KEY_UP_ARROW);
  } else if (strcmp(name, "DOWN") == 0) {
    tapKey(KEY_DOWN_ARROW);
  } else if (strcmp(name, "LEFT") == 0) {
    tapKey(KEY_LEFT_ARROW);
  } else if (strcmp(name, "RIGHT") == 0) {
    tapKey(KEY_RIGHT_ARROW);
  } else if (strcmp(name, "HOME") == 0) {
    tapKey(KEY_HOME);
  } else if (strcmp(name, "END") == 0) {
    tapKey(KEY_END);
  } else if (strcmp(name, "PAGEUP") == 0) {
    tapKey(KEY_PAGE_UP);
  } else if (strcmp(name, "PAGEDOWN") == 0) {
    tapKey(KEY_PAGE_DOWN);
  } else if (strcmp(name, "CTRL_C") == 0) {
    tapCombo2(KEY_LEFT_CTRL, 'c');
  } else if (strcmp(name, "CTRL_V") == 0) {
    tapCombo2(KEY_LEFT_CTRL, 'v');
  } else if (strcmp(name, "CTRL_X") == 0) {
    tapCombo2(KEY_LEFT_CTRL, 'x');
  } else if (strcmp(name, "CTRL_Z") == 0) {
    tapCombo2(KEY_LEFT_CTRL, 'z');
  } else if (strcmp(name, "CTRL_A") == 0) {
    tapCombo2(KEY_LEFT_CTRL, 'a');
  } else if (strcmp(name, "ALT_TAB") == 0) {
    tapCombo2(KEY_LEFT_ALT, KEY_TAB);
  } else if (strcmp(name, "WIN_R") == 0) {
    tapCombo2(KEY_LEFT_GUI, 'r');
  } else if (strcmp(name, "CTRL_ALT_DEL") == 0) {
    tapCombo3(KEY_LEFT_CTRL, KEY_LEFT_ALT, KEY_DELETE);
  } else if (strcmp(name, "F1") == 0) {
    tapKey(KEY_F1);
  } else if (strcmp(name, "F2") == 0) {
    tapKey(KEY_F2);
  } else if (strcmp(name, "F8") == 0) {
    tapKey(KEY_F8);
  } else if (strcmp(name, "F10") == 0) {
    tapKey(KEY_F10);
  } else if (strcmp(name, "F11") == 0) {
    tapKey(KEY_F11);
  } else if (strcmp(name, "F12") == 0) {
    tapKey(KEY_F12);
  } else {
    return false;
  }
  return true;
}

void processLine(const char* line) {
  if (strcmp(line, "PING") == 0) {
    Serial1.println("PONG");
    return;
  }

  if (strncmp(line, "TEXT:", 5) == 0) {
    typeTextSafe(line + 5);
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

  if (strncmp(line, "DELAY:", 6) == 0) {
    long ms = atol(line + 6);
    if (ms < 0) ms = 0;
    if (ms > 10000) ms = 10000;
    delay((unsigned long)ms);
    Serial1.println("OK");
    return;
  }

  if (line[0] == '\0') {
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
      cmdBuffer[cmdLen] = '\0';
      processLine(cmdBuffer);
      cmdLen = 0;
    } else if (cmdLen < MAX_LINE_LEN - 1) {
      cmdBuffer[cmdLen++] = c;
    }
  }
}

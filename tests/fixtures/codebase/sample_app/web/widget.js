// Embeddable chat widget.

class ChatWidget {
  constructor(root) {
    this.root = root;
  }

  render() {
    this.root.innerHTML = "<div class='chat'></div>";
    return this.root;
  }
}

function mount(root) {
  return new ChatWidget(root).render();
}
